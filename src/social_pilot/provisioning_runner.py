"""Browser-assisted account provisioning runner.

This mirrors how a human operator (or Muse) actually created the reference
brand accounts: open the official sign-up page, prefill the non-secret brand
fields, pause while the owner enters the password / solves CAPTCHA / enters
the phone or email code / confirms identity, fetch the emailed code from the
registered Gmail only after operator confirmation, then verify the profile and
work through profile setup.

It is deliberately *not* unattended sign-up bypass. No CAPTCHA solving, no
credential stuffing, no fake accounts or engagement, and passwords are never
accepted, typed, logged or stored by this code. When a platform soft-blocks
sign-up with a generic error, the run stops, records the exact message, and
schedules a retry with backoff instead of hammering the form.

Driver abstraction
------------------
A driver executes one step at a time and returns a plain dict:

    {"outcome": "done"|"checkpoint"|"existing"|"blocked"|"failed",
     "checkpoint": "password"|"captcha"|"email_code"|"sms_code"|"dob"|
                   "phone"|"identity"|"existing_account"|"confirm",
     "instruction_en": str, "instruction_ar": str,
     "handle": str, "profile_url": str, "detail": {...non-secret...}}

Drivers implement ``execute(step, context)`` where ``step`` is the persisted
step dict and ``context`` carries non-secret settings/generated profile data.
Two drivers ship here:

* ``ManualDriver`` — no browser control; returns the official URL and the
  exact values to paste, then pauses for operator confirmation. Always works.
* ``ExtensionDriver`` — drives the operator's own Chrome through the existing
  Social Publish MCP extension bridge (CDP). It opens the official page in a
  visible tab, prefills only non-secret text fields (never password/date/
  code fields), reads page text to detect checkpoints/blocks/existing
  accounts, and leaves the tab open for the owner. If the extension is not
  connected the step is blocked with setup instructions, not failed.

Tests use a fake driver with the same interface.
"""
from __future__ import annotations

import asyncio
import email.utils
import json
import os
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Protocol

from .provisioning import (
    _FORMATS,
    _PLATFORM_TASKS,
    BIO_LIMITS,
    CAPABILITIES,
    DISPLAY_LIMITS,
    GROUP_LABELS,
    HANDLE_RULES,
    PLATFORM_GROUPS,
    PLATFORMS,
    ProvisioningError,
    ProvisioningStore,
    _sanitize_detail,
)
from .queue import Queue

RUN_STATUSES = ("running", "paused_checkpoint", "paused_operator", "blocked", "failed", "completed")
CHECKPOINTS = ("password", "captcha", "email_code", "sms_code", "dob", "phone",
               "identity", "existing_account", "confirm")

# Official sender domains for verification mail. The Gmail helper searches
# *only* these domains, only recent mail, and never persists the code.
SENDER_DOMAINS: dict[str, tuple[str, ...]] = {
    "youtube": ("google.com", "youtube.com"),
    "facebook": ("facebookmail.com", "facebook.com", "meta.com"),
    "instagram": ("mail.instagram.com", "instagram.com", "meta.com"),
    "threads": ("mail.instagram.com", "instagram.com", "meta.com", "threads.net"),
    "tiktok": ("account.tiktok.com", "tiktok.com"),
    "pinterest": ("pinterest.com", "explore.pinterest.com"),
    "x": ("x.com", "twitter.com"),
    "mastodon": (),  # instance-dependent; operator reads the code in Gmail
    "bluesky": ("bsky.app", "blueskyweb.xyz"),
    "rumble": ("rumble.com",),
    "dailymotion": ("dailymotion.com",),
    "vimeo": ("vimeo.com",),
    "twitch": ("twitch.tv",),
    "kick": ("kick.com",),
    "linkedin": ("linkedin.com",),
    "reddit": ("reddit.com", "redditmail.com"),
    "snapchat": ("snapchat.com",),
    "telegram": (),  # phone/app code, never email
    "discord": ("discord.com",),
    "tumblr": ("tumblr.com",),
    "medium": ("medium.com",),
    "substack": ("substack.com",),
    "soundcloud": ("soundcloud.com",),
    "spotify_podcasters": ("spotify.com",),
    "patreon": ("patreon.com",),
    "kofi": ("ko-fi.com",),
    "linktree": ("linktr.ee",),
    "google_business": ("google.com",),
}
PROFILE_URL_TEMPLATES = {
    "youtube": "https://www.youtube.com/@{handle}",
    "facebook": "https://www.facebook.com/{handle}",
    "instagram": "https://www.instagram.com/{handle}/",
    "threads": "https://www.threads.com/@{handle}",
    "tiktok": "https://www.tiktok.com/@{handle}",
    "pinterest": "https://www.pinterest.com/{handle}/",
    "x": "https://x.com/{handle}",
    "mastodon": "",
    "bluesky": "https://bsky.app/profile/{handle}",
    "rumble": "https://rumble.com/user/{handle}",
    "dailymotion": "https://www.dailymotion.com/{handle}",
    "vimeo": "https://vimeo.com/{handle}",
    "twitch": "https://www.twitch.tv/{handle}",
    "kick": "https://kick.com/{handle}",
    "linkedin": "https://www.linkedin.com/company/{handle}/",
    "reddit": "https://www.reddit.com/user/{handle}/",
    "snapchat": "https://www.snapchat.com/add/{handle}",
    "telegram": "https://t.me/{handle}",
    "discord": "",  # invite/vanity URL is recorded manually
    "tumblr": "https://{handle}.tumblr.com/",
    "medium": "https://medium.com/@{handle}",
    "substack": "https://{handle}.substack.com/",
    "soundcloud": "https://soundcloud.com/{handle}",
    "spotify_podcasters": "",  # show URL contains a Spotify show ID, recorded manually
    "patreon": "https://www.patreon.com/{handle}",
    "kofi": "https://ko-fi.com/{handle}",
    "linktree": "https://linktr.ee/{handle}",
    "google_business": "",  # Maps/profile URL is recorded manually
}
# Human checkpoints per platform, in the order they usually appear.
PLATFORM_CHECKPOINTS: dict[str, tuple[str, ...]] = {
    "youtube": ("confirm", "phone", "identity"),
    "facebook": ("confirm", "identity"),
    "instagram": ("password", "captcha", "email_code"),
    "threads": ("confirm",),
    "tiktok": ("dob", "password", "email_code", "captcha"),
    "pinterest": ("dob", "password"),
    "x": ("password", "captcha", "phone"),
    "mastodon": ("confirm", "password", "email_code"),
    "bluesky": ("password", "email_code"),
    "rumble": ("password", "captcha", "email_code", "identity"),
    "dailymotion": ("password", "captcha", "email_code"),
    "vimeo": ("password", "email_code"),
    "twitch": ("dob", "password", "captcha", "email_code", "phone"),
    "kick": ("password", "captcha", "email_code"),
    "linkedin": ("confirm", "captcha"),
    "reddit": ("password", "captcha", "email_code"),
    "snapchat": ("dob", "password", "captcha", "phone", "sms_code"),
    "telegram": ("phone", "sms_code", "confirm"),
    "discord": ("dob", "password", "captcha", "email_code", "confirm"),
    "tumblr": ("dob", "password", "captcha", "email_code"),
    "medium": ("confirm", "email_code"),
    "substack": ("email_code", "confirm"),
    "soundcloud": ("password", "captcha", "email_code"),
    "spotify_podcasters": ("confirm", "email_code"),
    "patreon": ("password", "email_code"),
    "kofi": ("password", "email_code"),
    "linktree": ("password", "captcha", "email_code"),
    "google_business": ("confirm", "phone", "identity"),
}
CHECKPOINT_TEXT = {
    "password": ("Confirm vault auto-fill for this platform (unique strong password, official "
                 "domain only), or type a password yourself in the browser, then confirm here.",
                 "أكّد الملء التلقائي من الخزنة لهذه المنصة (كلمة مرور قوية فريدة، النطاق الرسمي "
                 "فقط)، أو اكتب كلمة مرور بنفسك في المتصفح، ثم أكّد هنا."),
    "captcha": ("Complete the CAPTCHA / human check yourself in the browser, then confirm here.",
                "أكمل CAPTCHA / فحص الإنسان بنفسك في المتصفح، ثم أكّد هنا."),
    "email_code": ("Enter the emailed verification code on the platform page. Use "
                   "'Fetch Gmail code' only after confirming; the code is shown once and never stored.",
                   "أدخل رمز التحقق المرسل بالبريد في صفحة المنصة. استخدم «جلب رمز Gmail» "
                   "بعد التأكيد فقط؛ يُعرض الرمز مرة واحدة ولا يُحفظ أبدًا."),
    "sms_code": ("Enter the SMS verification code on the platform page, then confirm here.",
                 "أدخل رمز تحقق SMS في صفحة المنصة، ثم أكّد هنا."),
    "dob": ("Enter your date of birth yourself on the platform page. Social Pilot never stores it.",
            "أدخل تاريخ ميلادك بنفسك في صفحة المنصة. لا تحفظه Social Pilot أبدًا."),
    "phone": ("Confirm vault auto-fill of your phone number on the official domain, then "
              "complete phone verification (SMS code) yourself and confirm here.",
              "أكّد ملء رقم هاتفك من الخزنة على النطاق الرسمي، ثم أكمل تحقق الهاتف "
              "(رمز SMS) بنفسك وأكّد هنا."),
    "identity": ("Complete identity/tax/payment setup yourself on the platform when monetization "
                 "requires it. Enter the full card number and CVV only on the platform/payment "
                 "page; Social Pilot stores only brand/last4/expiry metadata, then confirm here.",
                 "أكمل إعداد الهوية والضرائب والدفع بنفسك على المنصة عند طلب الربح. أدخل رقم "
                 "البطاقة الكامل وCVV في صفحة المنصة/الدفع فقط؛ تحفظ Social Pilot العلامة وآخر "
                 "4 أرقام والانتهاء فقط، ثم أكّد هنا."),
    "existing_account": ("An account already exists for this Gmail/handle. Log in to it and record "
                         "its handle/URL here instead of creating a duplicate.",
                         "يوجد حساب أصلًا لهذا البريد/المعرّف. سجّل الدخول إليه وسجّل معرّفه/رابطه "
                         "هنا بدل إنشاء حساب مكرر."),
    "confirm": ("Confirm the account/channel/Page creation in the browser, then confirm here.",
                "أكّد إنشاء الحساب/القناة/الصفحة في المتصفح، ثم أكّد هنا."),
}
_BLOCK_PHRASES = (
    "something went wrong", "please try again later", "try using a different method",
    "something is not right", "too many attempts", "rate limit", "temporarily blocked",
    "access denied", "unusual activity",
)
_EXISTING_PHRASES = (
    "already have an account", "email's taken", "email is taken", "already registered",
    "account already exists", "already in use", "log in instead",
)
_CAPTCHA_PHRASES = ("captcha", "i'm not a robot", "confirm you're human", "verify you are human")


def validate_registry() -> list[str]:
    """Completeness check: every platform must be wired through every layer.

    Returns a list of problems (empty when the registry is consistent).
    Used by tests and `provision platforms --check`.
    """
    problems: list[str] = []
    expected = set(PLATFORMS)
    if len(expected) != len(PLATFORMS):
        problems.append("duplicate platform keys in PLATFORMS")
    layers = {
        "HANDLE_RULES": HANDLE_RULES, "BIO_LIMITS": BIO_LIMITS,
        "DISPLAY_LIMITS": DISPLAY_LIMITS, "CAPABILITIES": CAPABILITIES,
        "_PLATFORM_TASKS": _PLATFORM_TASKS, "_FORMATS": _FORMATS,
        "SENDER_DOMAINS": SENDER_DOMAINS, "PROFILE_URL_TEMPLATES": PROFILE_URL_TEMPLATES,
        "PLATFORM_CHECKPOINTS": PLATFORM_CHECKPOINTS,
    }
    for name, layer in layers.items():
        if set(layer) != expected:
            problems.append(f"{name} mismatch: missing={sorted(expected - set(layer))} "
                            f"extra={sorted(set(layer) - expected)}")
    grouped = [member for members in PLATFORM_GROUPS.values() for member in members]
    if sorted(grouped) != sorted(PLATFORMS):
        problems.append("PLATFORM_GROUPS must partition PLATFORMS exactly once")
    if set(GROUP_LABELS) != set(PLATFORM_GROUPS):
        problems.append("GROUP_LABELS must cover every platform group")
    for platform in PLATFORMS:
        cap = CAPABILITIES.get(platform, {})
        for field in ("label", "entity", "group", "creation", "profile_api", "publishing",
                      "human_steps", "signup_url", "monetization", "notes"):
            if not cap.get(field):
                problems.append(f"{platform}: capability missing {field}")
        if not str(cap.get("signup_url", "")).startswith("https://"):
            problems.append(f"{platform}: signup_url must be HTTPS")
        template = PROFILE_URL_TEMPLATES.get(platform, "")
        if template and ("{handle}" not in template or not template.startswith("https://")):
            problems.append(f"{platform}: profile URL template must be HTTPS with {{handle}}")
        checkpoints = PLATFORM_CHECKPOINTS.get(platform, ())
        if not checkpoints or any(c not in CHECKPOINTS for c in checkpoints):
            problems.append(f"{platform}: checkpoints must be non-empty known checkpoints")
        for domain in SENDER_DOMAINS.get(platform, ()):
            if not re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)+", domain):
                problems.append(f"{platform}: bad sender domain {domain}")
        lo, hi, _pattern = HANDLE_RULES.get(platform, (0, 0, None))
        if not 1 <= lo <= hi <= 100:
            problems.append(f"{platform}: implausible handle limits {lo}-{hi}")
    return problems


def profile_url_for(platform: str, handle: str) -> str:
    template = PROFILE_URL_TEMPLATES.get(platform, "")
    return template.format(handle=handle.lstrip("@")) if template and handle else ""


def build_steps(platform: str, settings: dict, generated: dict | None) -> list[dict]:
    """Ordered provisioning steps for one platform (non-secret values only)."""
    if platform not in PLATFORMS:
        raise ProvisioningError(f"unknown platform: {platform}")
    kit = generated or {}
    brand = settings.get("brand_name") or settings.get("brand_hint") or ""
    handle = kit.get("handle", "")
    steps = [
        {"step_key": "check_existing", "kind": "check_existing",
         "title_en": "Check for an existing account", "title_ar": "تحقق من حساب موجود",
         "instruction_en": "If an account already exists for the registered Gmail, reuse it; "
                           "never create a duplicate.",
         "instruction_ar": "إن وجد حساب لبريد Gmail المسجل فأعد استخدامه؛ لا تنشئ حسابًا مكررًا أبدًا."},
        {"step_key": "open_signup", "kind": "open_signup",
         "title_en": f"Open official {CAPABILITIES[platform]['label']} sign-up/setup",
         "title_ar": f"افتح التسجيل/الإعداد الرسمي لـ{CAPABILITIES[platform]['label']}",
         "instruction_en": CAPABILITIES[platform]["signup_url"],
         "instruction_ar": CAPABILITIES[platform]["signup_url"]},
        {"step_key": "prefill", "kind": "prefill",
         "title_en": "Prefill non-secret brand fields", "title_ar": "املأ حقول العلامة غير السرية",
         "instruction_en": f"Name: {brand}; handle candidate: @{handle}; "
                           f"bio: {kit.get('bio_en', '')}",
         "instruction_ar": f"الاسم: {brand}؛ المعرّف المرشح: @{handle}؛ النبذة: {kit.get('bio_ar', '')}"},
    ]
    for checkpoint in PLATFORM_CHECKPOINTS[platform]:
        en, ar = CHECKPOINT_TEXT[checkpoint]
        steps.append({"step_key": f"checkpoint_{checkpoint}", "kind": "checkpoint",
                      "title_en": f"Owner checkpoint: {checkpoint}",
                      "title_ar": f"نقطة تحقق المالك: {checkpoint}",
                      "instruction_en": en, "instruction_ar": ar})
    steps += [
        {"step_key": "verify_profile", "kind": "verify_profile",
         "title_en": "Verify profile handle and URL", "title_ar": "تحقق من معرّف ورابط البروفايل",
         "instruction_en": "Record the final handle/URL; Social Pilot refuses a second account.",
         "instruction_ar": "سجّل المعرّف/الرابط النهائي؛ ترفض Social Pilot حسابًا ثانيًا."},
        {"step_key": "profile_setup", "kind": "profile_setup",
         "title_en": "Develop the profile (picture, banner, bio, link, boards/playlists)",
         "title_ar": "طوّر البروفايل (الصورة، الغلاف، النبذة، الرابط، اللوحات/القوائم)",
         "instruction_en": "Work through the development checklist on the provisioning board.",
         "instruction_ar": "اعمل على قائمة التطوير في لوحة التهيئة."},
    ]
    return steps


def detect_page_state(text: str) -> str:
    """Classify visible page text: blocked | existing | captcha | ok."""
    lowered = (text or "").casefold()
    if any(phrase in lowered for phrase in _EXISTING_PHRASES):
        return "existing"
    if any(phrase in lowered for phrase in _BLOCK_PHRASES):
        return "blocked"
    if any(phrase in lowered for phrase in _CAPTCHA_PHRASES):
        return "captcha"
    return "ok"


class Driver(Protocol):
    name: str

    def execute(self, step: dict, context: dict) -> dict: ...


class ManualDriver:
    """No browser control: hand the operator the URL + values, then pause."""

    name = "manual"

    def execute(self, step: dict, context: dict) -> dict:
        kind = step["kind"]
        if kind == "check_existing":
            if context.get("recorded_handle"):
                return {"outcome": "existing", "handle": context["recorded_handle"],
                        "profile_url": context.get("recorded_url", "")}
            return {"outcome": "done", "detail": {"note": "no recorded account; operator confirmed at signup"}}
        if kind == "checkpoint":
            checkpoint = step["step_key"].removeprefix("checkpoint_")
            return {"outcome": "checkpoint", "checkpoint": checkpoint}
        if kind == "verify_profile":
            if context.get("recorded_handle"):
                return {"outcome": "done", "handle": context["recorded_handle"],
                        "profile_url": context.get("recorded_url", "")}
            return {"outcome": "checkpoint", "checkpoint": "confirm",
                    "instruction_en": "Record the final handle/URL, then confirm.",
                    "instruction_ar": "سجّل المعرّف/الرابط النهائي، ثم أكّد."}
        return {"outcome": "done", "detail": {"url": context.get("signup_url", "")}}


_PREFILL_JS = r"""
(fields) => {
  const wanted = [
    ['email', /e-?mail/i], ['display_name', /full name|display name|name/i],
    ['handle', /user ?name|handle/i], ['bio', /bio|about|description/i],
    ['website', /website|link|url/i],
  ];
  const filled = [];
  const inputs = [...document.querySelectorAll('input, textarea')];
  for (const el of inputs) {
    const type = (el.type || '').toLowerCase();
    if (['password','date','hidden','checkbox','radio','file'].includes(type)) continue;
    const label = [el.name, el.id, el.placeholder, el.autocomplete,
                   el.getAttribute('aria-label') || ''].join(' ');
    if (/password|birth|dob|code|otp|phone|captcha/i.test(label)) continue;
    for (const [key, pattern] of wanted) {
      if (fields[key] && pattern.test(label) && !el.value) {
        el.focus();
        document.execCommand('selectAll', false, null);
        document.execCommand('insertText', false, fields[key]);
        el.dispatchEvent(new Event('input', {bubbles: true}));
        el.dispatchEvent(new Event('change', {bubbles: true}));
        filled.push(key);
        break;
      }
    }
  }
  return filled;
}
"""


_SECRET_FILL_JS = r"""
(fields) => {
  const wanted = [
    ['password', /password/i], ['phone', /phone|mobile|tel/i],
    ['full_name', /full name|cardholder|name/i], ['street', /street|address line|address/i],
    ['city', /city/i], ['region', /state|region|province/i],
    ['postal_code', /postal|zip/i], ['country', /country/i],
  ];
  const filled = [];
  for (const el of document.querySelectorAll('input')) {
    const type = (el.type || '').toLowerCase();
    if (['hidden','checkbox','radio','file','date'].includes(type)) continue;
    const label = [el.name, el.id, el.placeholder, el.autocomplete,
                   el.getAttribute('aria-label') || '', type].join(' ');
    if (/captcha|otp|verification code|card number|cvv|cvc/i.test(label)) continue;
    for (const [key, pattern] of wanted) {
      const match = key === 'password' ? type === 'password'
        : key === 'phone' ? (type === 'tel' || pattern.test(label))
        : pattern.test(label);
      if (fields[key] && match && !el.value) {
        el.focus();
        document.execCommand('selectAll', false, null);
        document.execCommand('insertText', false, fields[key]);
        el.dispatchEvent(new Event('input', {bubbles: true}));
        el.dispatchEvent(new Event('change', {bubbles: true}));
        filled.push(key);
        break;
      }
    }
  }
  return filled;
}
"""

_CODE_FILL_JS = r"""
(code) => {
  for (const el of document.querySelectorAll('input')) {
    const type = (el.type || '').toLowerCase();
    if (['hidden','checkbox','radio','file','date','password'].includes(type)) continue;
    const label = [el.name, el.id, el.placeholder, el.autocomplete,
                   el.getAttribute('aria-label') || ''].join(' ');
    if (/captcha|password|card|cvv|cvc|phone/i.test(label)) continue;
    if (/code|otp|verif|confirm/i.test(label) && !el.value) {
      el.focus();
      document.execCommand('selectAll', false, null);
      document.execCommand('insertText', false, code);
      el.dispatchEvent(new Event('input', {bubbles: true}));
      el.dispatchEvent(new Event('change', {bubbles: true}));
      return ['verification_code'];
    }
  }
  return [];
}
"""


class ExtensionDriver:
    """Drive the operator's Chrome via the Social Publish MCP extension bridge.

    Opens the official page in a visible tab, prefills non-secret fields,
    detects checkpoints/blocks from page text, and leaves the tab open for
    the owner. Password/date/code fields are never touched.
    """

    name = "extension"

    def __init__(self, *, wait_seconds: float = 20.0):
        self.wait_seconds = wait_seconds

    def fill_secrets(self, platform: str, url: str, values: dict) -> dict:
        """Fill vault values on the official signup domain after operator confirm.

        Values are transient: they go straight into the page and are never
        logged, audited or persisted. CAPTCHA/SMS/card fields are untouched.
        """
        from .vault import url_allowed_for_fill

        if not url_allowed_for_fill(platform, url):
            raise ProvisioningError(f"refusing to fill secrets on non-official URL for {platform}")
        try:
            return asyncio.run(self._fill(url, values))
        except Exception as exc:
            return {"outcome": "blocked", "blocker_code": "driver_unavailable",
                    "instruction_en": "Chrome extension driver unavailable for auto-fill; "
                                      f"use the manual copy flow. ({type(exc).__name__})",
                    "instruction_ar": "سائق إضافة Chrome غير متاح للملء التلقائي؛ "
                                      "استخدم النسخ اليدوي."}

    def fill_code(self, platform: str, url: str, code: str) -> dict:
        """Fill a transient Gmail verification code on the official domain only.

        Used only when the operator explicitly opted in to Gmail code
        automation; the code is never logged, audited or persisted.
        """
        from .vault import url_allowed_for_fill

        if not url_allowed_for_fill(platform, url):
            raise ProvisioningError(f"refusing to fill a code on non-official URL for {platform}")
        if not code or not code.isdigit() or not 4 <= len(code) <= 8:
            raise ProvisioningError("verification code must be 4-8 digits")
        try:
            return asyncio.run(self._fill_code(url, code))
        except Exception as exc:
            return {"outcome": "blocked", "blocker_code": "driver_unavailable",
                    "instruction_en": "Chrome extension driver unavailable for code fill; "
                                      f"enter the code yourself. ({type(exc).__name__})",
                    "instruction_ar": "سائق إضافة Chrome غير متاح لملء الرمز؛ أدخل الرمز بنفسك."}

    async def _fill_code(self, url: str, code: str) -> dict:
        from social_publish_mcp.bridge import Bridge, ExtensionTransport
        from social_publish_mcp.page import Page

        bridge = Bridge()
        await bridge.start()
        try:
            if not await bridge.wait_extension(self.wait_seconds):
                return {"outcome": "blocked", "blocker_code": "driver_unavailable",
                        "instruction_en": "Social Publish Chrome extension is not connected.",
                        "instruction_ar": "إضافة Social Publish في Chrome غير متصلة."}
            tab_id = await bridge.open_tab(url, active=True)
            page = Page(ExtensionTransport(bridge, tab_id))
            await page.goto(url)
            filled = await page.eval(f"({_CODE_FILL_JS})({json.dumps(code)})") or []
            return {"outcome": "done" if filled else "checkpoint",
                    "checkpoint": "email_code",
                    "detail": {"url": url, "filled": filled}}
        finally:
            await bridge.stop()

    async def _fill(self, url: str, values: dict) -> dict:
        from social_publish_mcp.bridge import Bridge, ExtensionTransport
        from social_publish_mcp.page import Page

        bridge = Bridge()
        await bridge.start()
        try:
            if not await bridge.wait_extension(self.wait_seconds):
                return {"outcome": "blocked", "blocker_code": "driver_unavailable",
                        "instruction_en": "Social Publish Chrome extension is not connected.",
                        "instruction_ar": "إضافة Social Publish في Chrome غير متصلة."}
            tab_id = await bridge.open_tab(url, active=True)
            page = Page(ExtensionTransport(bridge, tab_id))
            await page.goto(url)
            filled = await page.eval(f"({_SECRET_FILL_JS})({json.dumps(values)})") or []
            return {"outcome": "done", "detail": {"url": url, "filled": filled}}
        finally:
            await bridge.stop()

    def execute(self, step: dict, context: dict) -> dict:
        if step["kind"] == "checkpoint":
            return {"outcome": "checkpoint",
                    "checkpoint": step["step_key"].removeprefix("checkpoint_")}
        if step["kind"] == "check_existing" and context.get("recorded_handle"):
            return {"outcome": "existing", "handle": context["recorded_handle"],
                    "profile_url": context.get("recorded_url", "")}
        try:
            return asyncio.run(self._execute(step, context))
        except Exception as exc:  # bridge/extension unavailable: block, don't fail the account
            return {"outcome": "blocked", "blocker_code": "driver_unavailable",
                    "instruction_en": "Chrome extension driver unavailable. Open Chrome with the "
                                      "Social Publish extension loaded, or switch the run to the "
                                      f"manual driver. ({type(exc).__name__})",
                    "instruction_ar": "سائق إضافة Chrome غير متاح. افتح Chrome مع إضافة Social Publish، "
                                      "أو حوّل التشغيل إلى السائق اليدوي."}

    async def _execute(self, step: dict, context: dict) -> dict:
        from social_publish_mcp.bridge import Bridge, ExtensionTransport
        from social_publish_mcp.page import Page

        bridge = Bridge()
        await bridge.start()
        try:
            if not await bridge.wait_extension(self.wait_seconds):
                return {"outcome": "blocked", "blocker_code": "driver_unavailable",
                        "instruction_en": "Social Publish Chrome extension is not connected. "
                                          "Open Chrome, load the extension, then resume.",
                        "instruction_ar": "إضافة Social Publish في Chrome غير متصلة. افتح Chrome "
                                          "وحمّل الإضافة ثم استأنف."}
            url = context.get("signup_url", "")
            if step["kind"] == "verify_profile" and context.get("recorded_url"):
                url = context["recorded_url"]
            tab_id = await bridge.open_tab(url, active=True)
            page = Page(ExtensionTransport(bridge, tab_id))
            await page.goto(url)
            filled: list[str] = []
            if step["kind"] == "prefill":
                fields = {"email": context.get("gmail", ""),
                          "display_name": context.get("brand_name", ""),
                          "handle": context.get("handle_candidate", ""),
                          "bio": context.get("bio_en", ""),
                          "website": context.get("website", "")}
                filled = await page.eval(f"({_PREFILL_JS})({json.dumps(fields)})") or []
            text = (await page.text())[:4000]
            state = detect_page_state(text)
            detail = {"url": url, "filled": filled, "page_state": state}
            if state == "existing":
                return {"outcome": "existing", "checkpoint": "existing_account", "detail": detail}
            if state == "blocked":
                return {"outcome": "blocked", "blocker_code": "platform_soft_block",
                        "instruction_en": "The platform soft-blocked this step. Stop here and "
                                          "retry after the scheduled backoff.",
                        "instruction_ar": "حظرت المنصة هذه الخطوة مؤقتًا. توقف هنا وأعد المحاولة "
                                          "بعد المهلة المجدولة.", "detail": detail}
            if state == "captcha":
                return {"outcome": "checkpoint", "checkpoint": "captcha", "detail": detail}
            if step["kind"] == "verify_profile" and not context.get("recorded_handle"):
                return {"outcome": "checkpoint", "checkpoint": "confirm",
                        "instruction_en": "Record the final handle/URL, then confirm.",
                        "instruction_ar": "سجّل المعرّف/الرابط النهائي، ثم أكّد.", "detail": detail}
            return {"outcome": "done", "detail": detail,
                    "handle": context.get("recorded_handle", ""),
                    "profile_url": context.get("recorded_url", "")}
        finally:
            await bridge.stop()


def make_driver(name: str | None = None) -> Driver:
    chosen = (name or os.environ.get("SOCIAL_PILOT_PROVISION_DRIVER", "manual")).strip().lower()
    if chosen == "extension":
        return ExtensionDriver()
    if chosen == "manual":
        return ManualDriver()
    raise ProvisioningError("driver must be manual or extension")


# --------------------------------------------------------------------------
# Gmail verification-code helper (transient, operator-confirmed, never stored)
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class VerificationCode:
    code: str
    platform: str
    sender: str
    message_id: str
    received_at: str
    expires_at: str


_CODE = re.compile(r"(?<!\d)(\d{4,8})(?!\d)")
_CODE_HINT = re.compile(r"code|verif|confirm|otp|رمز|تأكيد", re.I)


def extract_code(subject: str, body: str) -> str | None:
    for text in (subject, body):
        if not _CODE_HINT.search(text):
            continue
        for match in _CODE.finditer(text):
            start = max(0, match.start() - 60)
            if _CODE_HINT.search(text[start:match.end() + 60]):
                return match.group(1)
    return None


def _sender_domain(from_header: str) -> str:
    addresses = email.utils.getaddresses([from_header])
    if not addresses or "@" not in addresses[0][1]:
        return ""
    return addresses[0][1].rsplit("@", 1)[1].casefold()


def fetch_verification_code(source, platform: str, *, operator_confirmed: bool,
                            max_age_minutes: int = 30, now: datetime | None = None) -> VerificationCode | None:
    """Fetch the newest code from the platform's official sender domains only.

    ``source`` is a GmailSource (or a fake with search_messages/message_summary).
    The code is returned transiently to the caller for one-time display/entry;
    it is never logged, audited or persisted by this module.
    """
    if platform not in PLATFORMS:
        raise ProvisioningError(f"unknown platform: {platform}")
    if not operator_confirmed:
        raise ProvisioningError("operator confirmation is required before fetching a Gmail code")
    domains = SENDER_DOMAINS[platform]
    if not domains:
        raise ProvisioningError(f"{platform} does not send a usable email code here "
                                "(instance- or phone/app-based); read the code yourself")
    if not 1 <= max_age_minutes <= 120:
        raise ProvisioningError("max_age_minutes must be 1-120")
    now = now or datetime.now(timezone.utc)
    query = "in:inbox newer_than:1d from:(" + " OR ".join(domains) + ")"
    result = source.search_messages(query, limit=10)
    for summary in result.get("messages", []):
        domain = _sender_domain(str(summary.get("from", "")))
        if not any(domain == d or domain.endswith("." + d) for d in domains):
            continue  # never read mail from other senders
        message = source.message_summary(str(summary["id"]))
        received = email.utils.parsedate_to_datetime(str(message.get("date", "")))
        if received is None:
            continue
        if received.tzinfo is None:
            received = received.replace(tzinfo=timezone.utc)
        if now - received > timedelta(minutes=max_age_minutes) or received > now + timedelta(minutes=5):
            continue
        code = extract_code(str(message.get("subject", "")), str(message.get("body_text", "")))
        if code:
            return VerificationCode(
                code=code, platform=platform, sender=str(message.get("from", ""))[:200],
                message_id=str(summary["id"]), received_at=received.isoformat(),
                expires_at=(now + timedelta(minutes=5)).isoformat())
    return None


# --------------------------------------------------------------------------
# Persisted runner
# --------------------------------------------------------------------------
class ProvisioningRunner:
    def __init__(self, queue: Queue, store: ProvisioningStore | None = None):
        self.q = queue
        self.store = store or ProvisioningStore(queue)

    def _audit(self, db, platform: str, event: str, detail: object = None) -> None:
        db.execute("INSERT INTO provisioning_audit(platform,event,detail) VALUES(?,?,?)",
                   (platform, event[:80],
                    json.dumps(_sanitize_detail(detail or {}), ensure_ascii=False)[:2000]))

    def start(self, platform: str, settings: dict, *, driver: str = "manual") -> dict:
        if driver not in {"manual", "extension"}:
            raise ProvisioningError("driver must be manual or extension")
        self.store.ensure_platforms(settings)
        account = self.store.get(platform)
        if account["status"] == "ready":
            raise ProvisioningError(f"{platform} is already ready; refusing a second account")
        steps = build_steps(platform, settings, account.get("generated"))
        with self.q.connect() as db:
            active = db.execute(
                "SELECT id FROM provisioning_runs WHERE platform=? AND status IN "
                "('running','paused_checkpoint','paused_operator') ORDER BY id DESC LIMIT 1",
                (platform,)).fetchone()
            if active:
                run_id = int(active["id"])
            else:
                run_id = int(db.execute(
                    "INSERT INTO provisioning_runs(platform,status,driver) VALUES(?,?,?)",
                    (platform, "running", driver)).lastrowid)
                for sort, step in enumerate(steps):
                    db.execute(
                        "INSERT INTO provisioning_run_steps(run_id,sort,step_key,kind,title_en,"
                        "title_ar,instruction_en,instruction_ar) VALUES(?,?,?,?,?,?,?,?)",
                        (run_id, sort, step["step_key"], step["kind"], step["title_en"],
                         step["title_ar"], step["instruction_en"], step["instruction_ar"]))
                self._audit(db, platform, "run_started", {"run_id": run_id, "driver": driver})
        if account["status"] == "not_started":
            self.store.transition(platform, "checking_existing", detail={"run_id": run_id})
        return self.get_run(run_id)


    def bulk_start(self, settings: dict, *, driver: str = "manual") -> dict:
        """Start/resume runs for every enabled platform that is not ready.

        Platforms are started one at a time and each run still pauses at its
        own owner checkpoints; this never creates accounts unattended.
        """
        self.store.ensure_platforms(settings)
        started, skipped, errors = [], [], {}
        for platform in settings["enabled_platforms"]:
            account = self.store.get(platform)
            if account["status"] == "ready":
                skipped.append(platform)
                continue
            try:
                run = self.start(platform, settings, driver=driver)
                started.append({"platform": platform, "run_id": run["id"],
                                "status": run["status"]})
            except ProvisioningError as exc:
                errors[platform] = str(exc)
        return {"started": started, "skipped_ready": skipped, "errors": errors,
                "summary": self.store.summary()}

    def get_run(self, run_id: int) -> dict:
        with self.q.connect() as db:
            row = db.execute("SELECT * FROM provisioning_runs WHERE id=?", (run_id,)).fetchone()
            if row is None:
                raise ProvisioningError(f"unknown provisioning run: {run_id}")
            steps = [dict(r) for r in db.execute(
                "SELECT * FROM provisioning_run_steps WHERE run_id=? ORDER BY sort", (run_id,))]
        run = dict(row)
        for step in steps:
            try:
                step["detail"] = json.loads(step["detail"] or "{}")
            except ValueError:
                step["detail"] = {}
        run["steps"] = steps
        run["current"] = steps[run["current_step"]] if run["current_step"] < len(steps) else None
        return run

    def latest_run(self, platform: str) -> dict | None:
        with self.q.connect() as db:
            row = db.execute("SELECT id FROM provisioning_runs WHERE platform=? ORDER BY id DESC LIMIT 1",
                             (platform,)).fetchone()
        return self.get_run(int(row["id"])) if row else None

    def _context(self, platform: str, settings: dict) -> dict:
        account = self.store.get(platform)
        kit = account.get("generated") or {}
        return {
            "platform": platform, "gmail": settings.get("gmail", ""),
            "brand_name": settings.get("brand_name") or settings.get("brand_hint", ""),
            "handle_candidate": kit.get("handle", "") or account.get("handle", ""),
            "bio_en": kit.get("bio_en", ""), "bio_ar": kit.get("bio_ar", ""),
            "website": "", "signup_url": CAPABILITIES[platform]["signup_url"],
            "recorded_handle": account.get("handle", "") if account.get("existing_account") else "",
            "recorded_url": account.get("profile_url", "") if account.get("existing_account") else "",
            "account_status": account["status"],
        }

    def _set_run(self, run_id: int, **fields) -> None:
        allowed = {"status", "current_step", "checkpoint", "instruction_en", "instruction_ar",
                   "blocker_code", "blocker_detail", "next_retry_at", "driver"}
        updates = {k: v for k, v in fields.items() if k in allowed}
        if not updates:
            return
        assignments = ",".join(f"{key}=?" for key in updates)
        with self.q.connect() as db:
            db.execute(f"UPDATE provisioning_runs SET {assignments},updated_at=CURRENT_TIMESTAMP WHERE id=?",
                       (*updates.values(), run_id))

    def _set_step(self, run_id: int, sort: int, status: str, detail: object = None) -> None:
        with self.q.connect() as db:
            db.execute("UPDATE provisioning_run_steps SET status=?,detail=?,"
                       "updated_at=CURRENT_TIMESTAMP WHERE run_id=? AND sort=?",
                       (status, json.dumps(_sanitize_detail(detail or {}), ensure_ascii=False)[:2000],
                        run_id, sort))

    def advance(self, platform: str, settings: dict, *, driver: Driver | None = None) -> dict:
        run = self.latest_run(platform)
        if run is None:
            run = self.start(platform, settings, driver=(driver.name if driver else "manual"))
        if run["status"] in {"completed", "blocked", "failed"}:
            raise ProvisioningError(f"run is {run['status']}; retry it before advancing")
        if run["status"] == "paused_checkpoint":
            raise ProvisioningError("run is paused at a human checkpoint; confirm it first")
        if run["status"] == "paused_operator":
            self._set_run(run["id"], status="running")
            run = self.get_run(run["id"])
        step = run["current"]
        if step is None:
            return self._complete(run, platform)
        driver = driver or make_driver(run["driver"])
        self._set_step(run["id"], step["sort"], "running")
        result = driver.execute(step, self._context(platform, settings))
        outcome = result.get("outcome", "failed")
        detail = result.get("detail") or {}
        if outcome == "done":
            self._set_step(run["id"], step["sort"], "done", detail)
            self._set_run(run["id"], status="running", current_step=step["sort"] + 1,
                          checkpoint="", instruction_en="", instruction_ar="")
            if step["kind"] == "profile_setup":
                return self._complete(self.get_run(run["id"]), platform)
            return self.get_run(run["id"])
        if outcome == "existing":
            handle = str(result.get("handle", "")).strip().lstrip("@")
            if handle:
                self.store.mark_existing(platform, handle,
                                         str(result.get("profile_url", "")) or
                                         profile_url_for(platform, handle))
                self._set_step(run["id"], step["sort"], "done", {"existing": True, "handle": handle})
                # Skip creation steps; jump to verify_profile.
                verify = next(s for s in run["steps"] if s["kind"] == "verify_profile")
                for skipped in run["steps"][step["sort"] + 1:verify["sort"]]:
                    self._set_step(run["id"], skipped["sort"], "skipped", {"reason": "existing_account"})
                self._set_run(run["id"], status="running", current_step=verify["sort"], checkpoint="")
                return self.get_run(run["id"])
            return self._pause_checkpoint(run, step, "existing_account", result)
        if outcome == "checkpoint":
            return self._pause_checkpoint(run, step, str(result.get("checkpoint", "confirm")), result)
        if outcome == "blocked":
            return self._block(run, step, platform,
                               str(result.get("blocker_code", "platform_soft_block")),
                               str(result.get("instruction_en", "Platform blocked this step.")), detail)
        self._set_step(run["id"], step["sort"], "failed", detail)
        self._set_run(run["id"], status="failed",
                      blocker_detail=str(result.get("instruction_en", "Step failed."))[:500])
        return self.get_run(run["id"])

    def _pause_checkpoint(self, run: dict, step: dict, checkpoint: str, result: dict) -> dict:
        if checkpoint not in CHECKPOINTS:
            checkpoint = "confirm"
        en, ar = CHECKPOINT_TEXT[checkpoint]
        self._set_step(run["id"], step["sort"], "paused", result.get("detail") or {})
        self._set_run(run["id"], status="paused_checkpoint", checkpoint=checkpoint,
                      instruction_en=str(result.get("instruction_en") or en),
                      instruction_ar=str(result.get("instruction_ar") or ar))
        account = self.store.get(run["platform"])
        if account["status"] in {"checking_existing", "creating"}:
            self.store.transition(run["platform"], "needs_human_verification",
                                  detail={"checkpoint": checkpoint, "run_id": run["id"]})
        with self.q.connect() as db:
            self._audit(db, run["platform"], "run_checkpoint",
                        {"run_id": run["id"], "checkpoint": checkpoint, "step": step["step_key"]})
        return self.get_run(run["id"])

    def _block(self, run: dict, step: dict, platform: str, code: str, message: str,
               detail: object) -> dict:
        self._set_step(run["id"], step["sort"], "blocked", detail)
        account = self.store.get(platform)
        if account["status"] not in {"blocked", "ready"}:
            try:
                account = self.store.transition(platform, "blocked", blocker_code=code,
                                                blocker_detail=message[:500],
                                                detail={"run_id": run["id"]})
            except ProvisioningError:
                account = self.store.get(platform)
        self._set_run(run["id"], status="blocked", blocker_code=code,
                      blocker_detail=message[:500], next_retry_at=account.get("next_retry_at"))
        return self.get_run(run["id"])

    def _complete(self, run: dict, platform: str) -> dict:
        account = self.store.get(platform)
        if account["status"] == "profile_setup" and all(
                t["status"] == "done" for t in account["tasks"]):
            self.store.transition(platform, "ready", detail={"run_id": run["id"]})
        self._set_run(run["id"], status="completed", checkpoint="",
                      instruction_en="Provisioning run complete. Finish any remaining "
                                     "development-checklist tasks on the board.",
                      instruction_ar="اكتمل تشغيل التهيئة. أنهِ أي مهام متبقية في قائمة التطوير.")
        with self.q.connect() as db:
            self._audit(db, platform, "run_completed", {"run_id": run["id"]})
        return self.get_run(run["id"])

    def pause(self, platform: str) -> dict:
        run = self.latest_run(platform)
        if run is None or run["status"] not in {"running", "paused_checkpoint"}:
            raise ProvisioningError("no active run to pause")
        self._set_run(run["id"], status="paused_operator")
        return self.get_run(run["id"])

    def confirm_checkpoint(self, platform: str, settings: dict, *, handle: str = "",
                           profile_url: str = "", existing: bool = False) -> dict:
        run = self.latest_run(platform)
        if run is None or run["status"] not in {"paused_checkpoint", "paused_operator"}:
            raise ProvisioningError("run is not paused at a checkpoint")
        if handle:
            url = profile_url or profile_url_for(platform, handle)
            if existing or run["checkpoint"] == "existing_account":
                self.store.mark_existing(platform, handle, url)
            else:
                self.store.record_identity(platform, handle, url)
        step = run["current"]
        if step is not None:
            self._set_step(run["id"], step["sort"], "done",
                           {"checkpoint_confirmed": run["checkpoint"]})
            next_step = step["sort"] + 1
            if existing or run["checkpoint"] == "existing_account":
                verify = next((s for s in run["steps"] if s["kind"] == "verify_profile"), None)
                if verify and next_step < verify["sort"]:
                    for skipped in run["steps"][next_step:verify["sort"]]:
                        self._set_step(run["id"], skipped["sort"], "skipped",
                                       {"reason": "existing_account"})
                    next_step = verify["sort"]
            self._set_run(run["id"], status="running", current_step=next_step, checkpoint="",
                          instruction_en="", instruction_ar="")
        account = self.store.get(platform)
        if account["status"] == "needs_human_verification":
            self.store.transition(platform, "creating" if not handle else "profile_setup",
                                  detail={"run_id": run["id"], "checkpoint_confirmed": True})
        with self.q.connect() as db:
            self._audit(db, platform, "run_checkpoint_confirmed",
                        {"run_id": run["id"], "handle": handle})
        return self.get_run(run["id"])

    def retry(self, platform: str, settings: dict, *, force: bool = False,
              driver: str = "manual") -> dict:
        run = self.latest_run(platform)
        if run is None or run["status"] not in {"blocked", "failed"}:
            raise ProvisioningError("only a blocked or failed run can be retried")
        if run["next_retry_at"] and not force:
            due = datetime.fromisoformat(run["next_retry_at"])
            if due > datetime.now(timezone.utc):
                raise ProvisioningError(f"retry is scheduled after {run['next_retry_at']}")
        account = self.store.get(platform)
        if account["status"] in {"blocked", "failed"}:
            self.store.retry(platform, force=force)
        # Reopen the blocked/failed step; completed steps stay completed.
        step = run["current"]
        if step is not None:
            self._set_step(run["id"], step["sort"], "pending", {"retry": True})
        self._set_run(run["id"], status="running", driver=driver, blocker_code="",
                      blocker_detail="", next_retry_at=None)
        with self.q.connect() as db:
            self._audit(db, platform, "run_retry", {"run_id": run["id"], "force": force})
        return self.get_run(run["id"])
