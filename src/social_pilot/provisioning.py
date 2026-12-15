"""Settings-driven account provisioning and page/profile development.

This module deliberately does *not* create accounts by itself. Most platforms
require a human at trust checkpoints (secure password entry, CAPTCHA, SMS or
phone verification, identity/tax/payment setup) and prohibit automated
sign-up. Social Pilot therefore automates everything around those checkpoints:
it validates operator settings, generates the brand/profile/calendar with the
configured AI provider (or a deterministic fallback), tracks each platform in
a resumable state machine, records existing accounts so they are never
duplicated, and produces a per-platform development checklist that separates
official-API work from guided and human-only steps.

Secrets are never accepted here: platform passwords, API keys and dates of
birth are rejected by validation and stripped from audit details. AI keys stay
in environment variables; settings only store the *name* of the variable.
"""
from __future__ import annotations

import json
import re
from datetime import date, datetime, time, timedelta, timezone
from urllib.parse import urlparse
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .config import Settings
from .llm import LLMError, chat_json, llm_configured
from .queue import Queue

PLATFORMS = (
    # Original nine (order kept for backward compatibility).
    "youtube", "facebook", "instagram", "threads", "tiktok",
    "pinterest", "x", "mastodon", "bluesky",
    # Video / live
    "rumble", "dailymotion", "vimeo", "twitch", "kick",
    # Social / community
    "linkedin", "reddit", "snapchat", "telegram", "discord", "tumblr",
    # Publishing / audio
    "medium", "substack", "soundcloud", "spotify_podcasters",
    # Monetization / business / link-in-bio
    "patreon", "kofi", "linktree", "google_business",
)
PLATFORM_GROUPS: dict[str, tuple[str, ...]] = {
    "video": ("youtube", "tiktok", "rumble", "dailymotion", "vimeo"),
    "live": ("twitch", "kick"),
    "social": ("facebook", "instagram", "threads", "pinterest", "x",
               "snapchat", "tumblr", "mastodon", "bluesky"),
    "community": ("reddit", "telegram", "discord"),
    "publishing": ("medium", "substack"),
    "audio": ("soundcloud", "spotify_podcasters"),
    "monetization": ("patreon", "kofi"),
    "business": ("linkedin", "linktree", "google_business"),
}
GROUP_LABELS = {
    "video": ("Video", "فيديو"), "live": ("Live streaming", "بث مباشر"),
    "social": ("Social", "اجتماعي"), "community": ("Community", "مجتمع"),
    "publishing": ("Publishing", "نشر وكتابة"), "audio": ("Audio / podcast", "صوت وبودكاست"),
    "monetization": ("Monetization", "ربح ودعم"), "business": ("Business", "أعمال"),
}


def platform_group(platform: str) -> str:
    for group, members in PLATFORM_GROUPS.items():
        if platform in members:
            return group
    raise ProvisioningError(f"unknown platform: {platform}")
STATUSES = (
    "not_started", "checking_existing", "needs_human_verification", "creating",
    "profile_setup", "ready", "blocked", "failed",
)
TRANSITIONS: dict[str, set[str]] = {
    "not_started": {"checking_existing", "needs_human_verification", "blocked", "failed"},
    "checking_existing": {"needs_human_verification", "creating", "profile_setup",
                          "blocked", "failed", "not_started"},
    "needs_human_verification": {"checking_existing", "creating", "profile_setup", "blocked", "failed"},
    "creating": {"needs_human_verification", "profile_setup", "blocked", "failed"},
    "profile_setup": {"ready", "needs_human_verification", "blocked", "failed"},
    "ready": {"profile_setup", "blocked"},
    "blocked": {"checking_existing", "needs_human_verification", "creating", "profile_setup",
                "failed", "not_started"},
    "failed": {"checking_existing", "not_started", "blocked"},
}
# (min, max, pattern) for the public handle/username on each platform.
HANDLE_RULES: dict[str, tuple[int, int, re.Pattern]] = {
    "youtube": (3, 30, re.compile(r"[a-z0-9._-]+")),
    "facebook": (5, 50, re.compile(r"[a-z0-9.]+")),
    "instagram": (1, 30, re.compile(r"[a-z0-9._]+")),
    "threads": (1, 30, re.compile(r"[a-z0-9._]+")),
    "tiktok": (2, 24, re.compile(r"[a-z0-9._]+")),
    "pinterest": (3, 30, re.compile(r"[a-z0-9_]+")),
    "x": (1, 15, re.compile(r"[a-z0-9_]+")),
    "mastodon": (1, 30, re.compile(r"[a-z0-9_]+")),
    "bluesky": (3, 63, re.compile(r"[a-z0-9-]+")),
    "rumble": (3, 30, re.compile(r"[a-z0-9_]+")),
    "dailymotion": (3, 30, re.compile(r"[a-z0-9_]+")),
    "vimeo": (3, 32, re.compile(r"[a-z0-9-]+")),
    "twitch": (4, 25, re.compile(r"[a-z0-9_]+")),
    "kick": (3, 25, re.compile(r"[a-z0-9_]+")),
    "linkedin": (3, 100, re.compile(r"[a-z0-9-]+")),
    "reddit": (3, 20, re.compile(r"[a-z0-9_-]+")),
    "snapchat": (3, 15, re.compile(r"[a-z][a-z0-9._-]*")),
    "telegram": (5, 32, re.compile(r"[a-z0-9_]+")),
    "discord": (2, 32, re.compile(r"[a-z0-9._]+")),
    "tumblr": (1, 32, re.compile(r"[a-z0-9-]+")),
    "medium": (1, 30, re.compile(r"[a-z0-9_]+")),
    "substack": (3, 30, re.compile(r"[a-z0-9-]+")),
    "soundcloud": (3, 25, re.compile(r"[a-z0-9_-]+")),
    "spotify_podcasters": (3, 50, re.compile(r"[a-z0-9-]+")),
    "patreon": (3, 30, re.compile(r"[a-z0-9_]+")),
    "kofi": (3, 30, re.compile(r"[a-z0-9_]+")),
    "linktree": (3, 30, re.compile(r"[a-z0-9._]+")),
    "google_business": (3, 50, re.compile(r"[a-z0-9-]+")),
}
BIO_LIMITS = {"youtube": 1000, "facebook": 255, "instagram": 150, "threads": 150,
              "tiktok": 80, "pinterest": 500, "x": 160, "mastodon": 500, "bluesky": 256,
              "rumble": 500, "dailymotion": 500, "vimeo": 500, "twitch": 300, "kick": 160,
              "linkedin": 120, "reddit": 200, "snapchat": 250, "telegram": 255,
              "discord": 190, "tumblr": 500, "medium": 160, "substack": 500,
              "soundcloud": 500, "spotify_podcasters": 1000, "patreon": 500, "kofi": 500,
              "linktree": 80, "google_business": 750}
DISPLAY_LIMITS = {"youtube": 100, "facebook": 75, "instagram": 64, "threads": 64,
                  "tiktok": 30, "pinterest": 65, "x": 50, "mastodon": 30, "bluesky": 64,
                  "rumble": 50, "dailymotion": 50, "vimeo": 64, "twitch": 25, "kick": 25,
                  "linkedin": 100, "reddit": 30, "snapchat": 50, "telegram": 128,
                  "discord": 32, "tumblr": 64, "medium": 50, "substack": 100,
                  "soundcloud": 50, "spotify_podcasters": 100, "patreon": 100, "kofi": 64,
                  "linktree": 50, "google_business": 100}
# What can be automated, what is guided, and what only the account owner can do.
CAPABILITIES: dict[str, dict] = {
    "youtube": {
        "label": "YouTube", "creation": "guided_browser", "profile_api": "partial",
        "publishing": "official_api_or_guided",
        "human_steps": ["google_sign_in", "channel_creation_confirm", "phone_verification",
                        "identity_tax_payment"],
        "signup_url": "https://www.youtube.com/create_channel",
        "notes": "Channel creation is a Google-account flow; description, keywords and banner "
                 "can be applied through the YouTube Data API after OAuth. Custom thumbnails "
                 "and monetization need phone/identity verification by the owner.",
    },
    "facebook": {
        "label": "Facebook Page", "creation": "guided_browser", "profile_api": "partial",
        "publishing": "official_api_or_guided",
        "human_steps": ["facebook_login", "page_creation_confirm", "identity_tax_payment"],
        "signup_url": "https://www.facebook.com/pages/create",
        "notes": "A Page is created from the owner's real Facebook profile; never create a "
                 "second personal profile. Page metadata/publishing can use the Graph API "
                 "with the owner's token after setup.",
    },
    "instagram": {
        "label": "Instagram", "creation": "guided_browser", "profile_api": "partial",
        "publishing": "official_api_or_guided",
        "human_steps": ["secure_password_entry", "captcha", "email_or_sms_code"],
        "signup_url": "https://www.instagram.com/accounts/emailsignup/",
        "notes": "Sign-up needs a password set by the owner plus CAPTCHA/code checks. "
                 "Switch to a Creator account after creation; some link editing is mobile-only.",
    },
    "threads": {
        "label": "Threads", "creation": "guided_browser", "profile_api": "partial",
        "publishing": "official_api_or_guided",
        "human_steps": ["instagram_login_confirm"],
        "signup_url": "https://www.threads.com/",
        "notes": "Threads activates from the Instagram identity; finish Instagram first and "
                 "reuse the same handle, picture, bio and link.",
    },
    "tiktok": {
        "label": "TikTok", "creation": "guided_browser", "profile_api": "limited",
        "publishing": "guided",
        "human_steps": ["secure_password_entry", "email_or_sms_code", "captcha", "date_of_birth_entry"],
        "signup_url": "https://www.tiktok.com/signup",
        "notes": "Email sign-up sends a short-lived code; if resend is refused, stop and retry "
                 "later instead of hammering the form. Creator Rewards availability depends "
                 "on country and is not guaranteed.",
    },
    "pinterest": {
        "label": "Pinterest", "creation": "guided_browser", "profile_api": "partial",
        "publishing": "official_api_or_guided",
        "human_steps": ["secure_password_entry", "date_of_birth_entry"],
        "signup_url": "https://www.pinterest.com/business/create/",
        "notes": "Check whether the Gmail address already has an account first; convert/reuse "
                 "it instead of creating a duplicate.",
    },
    "x": {
        "label": "X", "creation": "guided_browser", "profile_api": "limited",
        "publishing": "official_api_or_guided",
        "human_steps": ["google_or_secure_password_entry", "captcha", "phone_verification"],
        "signup_url": "https://x.com/i/flow/signup",
        "notes": "X frequently soft-blocks automated sign-up with a generic error; stop, keep "
                 "the chosen handle recorded, and retry later. Premium is never required here.",
    },
    "mastodon": {
        "label": "Mastodon", "creation": "guided_browser", "profile_api": "official_api",
        "publishing": "official_api",
        "human_steps": ["instance_signup_confirm", "access_token_creation"],
        "signup_url": "https://joinmastodon.org/servers",
        "notes": "Pick an instance whose rules fit the niche; publishing then uses the official "
                 "REST API with a scoped token kept in the environment.",
    },
    "bluesky": {
        "label": "Bluesky", "creation": "guided_browser", "profile_api": "official_api",
        "publishing": "official_api",
        "human_steps": ["secure_password_entry", "app_password_creation"],
        "signup_url": "https://bsky.app/",
        "notes": "Publishing uses official AT Protocol endpoints with an app password kept in "
                 "the environment, never the main account password.",
    },
}
CAPABILITIES.update({
    "rumble": {
        "label": "Rumble", "entity": "channel", "creation": "guided_browser",
        "profile_api": "limited", "publishing": "guided",
        "human_steps": ["secure_password_entry", "email_code", "captcha", "identity_tax_payment"],
        "signup_url": "https://rumble.com/register.php",
        "monetization": "Ad/licensing revenue after channel verification; identity, tax and "
                        "payment setup by the owner; approval and rates are Rumble's decision.",
        "notes": "Create the account, then a channel under it. Record the channel URL; "
                 "user and channel URLs differ.",
    },
    "dailymotion": {
        "label": "Dailymotion", "entity": "channel", "creation": "guided_browser",
        "profile_api": "partial", "publishing": "official_api_or_guided",
        "human_steps": ["secure_password_entry", "email_code", "captcha", "identity_tax_payment"],
        "signup_url": "https://www.dailymotion.com/register",
        "monetization": "Partner monetization is eligibility/review based; owner completes "
                        "identity, tax and payment details.",
        "notes": "Claim the channel name/handle during sign-up; API publishing needs the "
                 "owner's developer credentials kept in the environment.",
    },
    "vimeo": {
        "label": "Vimeo", "entity": "channel", "creation": "guided_browser",
        "profile_api": "official_api", "publishing": "official_api_or_guided",
        "human_steps": ["secure_password_entry", "email_code"],
        "signup_url": "https://vimeo.com/join",
        "monetization": "No general ad share; money comes from paid plans, rentals/OTT or "
                        "client work. A paid plan purchase is always the owner's decision.",
        "notes": "Free accounts have upload limits. Set the custom URL/handle in profile settings.",
    },
    "twitch": {
        "label": "Twitch", "entity": "channel", "creation": "guided_browser",
        "profile_api": "official_api", "publishing": "guided",
        "human_steps": ["secure_password_entry", "date_of_birth_entry", "email_code",
                        "captcha", "phone_verification", "identity_tax_payment"],
        "signup_url": "https://www.twitch.tv/signup",
        "monetization": "Affiliate/Partner programs have follower/viewer/stream thresholds, "
                        "then owner identity, tax and payment setup.",
        "notes": "Username becomes the channel URL. Enable 2FA before streaming.",
    },
    "kick": {
        "label": "Kick", "entity": "channel", "creation": "guided_browser",
        "profile_api": "limited", "publishing": "guided",
        "human_steps": ["secure_password_entry", "email_code", "captcha",
                        "identity_tax_payment"],
        "signup_url": "https://kick.com/signup",
        "monetization": "Partner/affiliate revenue is eligibility based and paid only after "
                        "owner identity, tax and payment setup.",
        "notes": "Claim the channel slug at sign-up; enable 2FA and set stream rules/moderation.",
    },
    "linkedin": {
        "label": "LinkedIn Page", "entity": "page", "creation": "guided_browser",
        "profile_api": "partial", "publishing": "official_api_or_guided",
        "human_steps": ["linkedin_login", "page_creation_confirm", "identity_verification"],
        "signup_url": "https://www.linkedin.com/company/setup/new/",
        "monetization": "No general creator ad share; value is leads, newsletter reach and "
                        "sponsored work. Page ads are paid by the owner, never auto-bought.",
        "notes": "A Page is created from the owner's real personal profile (an account with "
                 "connections/history may be required). Never create a fake personal profile.",
    },
    "reddit": {
        "label": "Reddit", "entity": "profile", "creation": "guided_browser",
        "profile_api": "official_api", "publishing": "official_api_or_guided",
        "human_steps": ["secure_password_entry", "captcha", "email_code"],
        "signup_url": "https://www.reddit.com/register/",
        "monetization": "Contributor Program needs eligibility (country, karma, awards) and "
                        "owner identity/payment setup; most communities forbid self-promo spam.",
        "notes": "Usernames cannot be changed later. A subreddit is a separate community "
                 "entity created only after the account is established and rules allow it.",
    },
    "snapchat": {
        "label": "Snapchat", "entity": "public_profile", "creation": "guided_browser",
        "profile_api": "limited", "publishing": "guided",
        "human_steps": ["date_of_birth_entry", "secure_password_entry", "phone_verification",
                        "captcha", "identity_tax_payment"],
        "signup_url": "https://accounts.snapchat.com/accounts/signup",
        "monetization": "Spotlight/Public Profile monetization is eligibility/invite based "
                        "with owner identity, tax and payment setup.",
        "notes": "Usernames cannot be changed. Convert to a Public Profile for a brand "
                 "presence; much setup is mobile-app only.",
    },
    "telegram": {
        "label": "Telegram Channel", "entity": "channel", "creation": "guided_browser",
        "profile_api": "official_api", "publishing": "official_api_or_guided",
        "human_steps": ["phone_verification", "sms_code", "channel_creation_confirm"],
        "signup_url": "https://telegram.org/",
        "monetization": "Channel ad revenue sharing needs a large subscriber base and an "
                        "eligible country, paid via Telegram's system; not guaranteed.",
        "notes": "Telegram accounts are phone-number based and created in the app; the "
                 "channel username (t.me/...) is claimed after sign-in. A bot token for "
                 "publishing stays in the environment, never in settings.",
    },
    "discord": {
        "label": "Discord Server", "entity": "server", "creation": "guided_browser",
        "profile_api": "official_api", "publishing": "official_api_or_guided",
        "human_steps": ["secure_password_entry", "date_of_birth_entry", "email_code",
                        "captcha", "identity_tax_payment"],
        "signup_url": "https://discord.com/register",
        "monetization": "Server Subscriptions need eligibility, an eligible country and owner "
                        "identity/payment setup; most servers earn nothing directly.",
        "notes": "Create the owner account first, then the server/community. Record the "
                 "invite or vanity URL; bot tokens stay in the environment.",
    },
    "tumblr": {
        "label": "Tumblr", "entity": "blog", "creation": "guided_browser",
        "profile_api": "official_api", "publishing": "official_api_or_guided",
        "human_steps": ["secure_password_entry", "date_of_birth_entry", "captcha", "email_code"],
        "signup_url": "https://www.tumblr.com/register",
        "monetization": "Tips/Post+ style features are eligibility and country dependent; "
                        "treat Tumblr mainly as discovery/community.",
        "notes": "The blog name becomes the subdomain; claim it at sign-up.",
    },
    "medium": {
        "label": "Medium", "entity": "publication", "creation": "guided_browser",
        "profile_api": "limited", "publishing": "guided",
        "human_steps": ["email_or_google_sign_in", "publication_creation_confirm",
                        "identity_tax_payment"],
        "signup_url": "https://medium.com/m/signin",
        "monetization": "Partner Program needs an eligible country, membership rules and "
                        "owner tax/payment setup; earnings depend on member reading time.",
        "notes": "Sign in with the registered Gmail, claim the @username, then create a "
                 "publication for the brand if wanted.",
    },
    "substack": {
        "label": "Substack", "entity": "publication", "creation": "guided_browser",
        "profile_api": "limited", "publishing": "guided",
        "human_steps": ["email_code", "publication_creation_confirm", "identity_tax_payment"],
        "signup_url": "https://substack.com/signup",
        "monetization": "Paid subscriptions via Stripe (eligible country, owner identity/tax/"
                        "bank); Substack takes a revenue share.",
        "notes": "The publication subdomain is claimed at setup; import only subscriber lists "
                 "you lawfully own with consent.",
    },
    "soundcloud": {
        "label": "SoundCloud", "entity": "profile", "creation": "guided_browser",
        "profile_api": "partial", "publishing": "official_api_or_guided",
        "human_steps": ["secure_password_entry", "email_code", "captcha",
                        "identity_tax_payment"],
        "signup_url": "https://soundcloud.com/signup",
        "monetization": "Premier monetization is eligibility based (original audio, rights, "
                        "owner payment setup); upload only audio you own or licensed.",
        "notes": "The permalink/handle is set in profile settings; narration/podcast audio "
                 "fits documentary brands.",
    },
    "spotify_podcasters": {
        "label": "Spotify for Podcasters", "entity": "podcast_show",
        "creation": "guided_browser", "profile_api": "limited", "publishing": "guided",
        "human_steps": ["spotify_sign_in", "show_creation_confirm", "identity_tax_payment"],
        "signup_url": "https://podcasters.spotify.com/",
        "monetization": "Ads/subscriptions for shows are eligibility and country dependent; "
                        "owner completes identity, tax and payment setup.",
        "notes": "Sign in with a Spotify account (create one with the registered Gmail if "
                 "needed), then create the show. Record the show URL; the generated handle "
                 "is only a show-name slug candidate.",
    },
    "patreon": {
        "label": "Patreon", "entity": "creator_page", "creation": "guided_browser",
        "profile_api": "partial", "publishing": "guided",
        "human_steps": ["secure_password_entry", "email_code", "identity_tax_payment"],
        "signup_url": "https://www.patreon.com/signup",
        "monetization": "Memberships minus Patreon/payment fees; payout needs owner identity, "
                        "tax forms and bank/payment details.",
        "notes": "Claim the creator page URL, set tiers honestly, and launch only when "
                 "member benefits are real.",
    },
    "kofi": {
        "label": "Ko-fi", "entity": "creator_page", "creation": "guided_browser",
        "profile_api": "limited", "publishing": "guided",
        "human_steps": ["secure_password_entry", "email_code", "identity_tax_payment"],
        "signup_url": "https://ko-fi.com/account/register",
        "monetization": "Tips/memberships/shop via the owner's Stripe or PayPal; fees and "
                        "country availability apply.",
        "notes": "Claim the page slug at sign-up and connect payout only as the owner.",
    },
    "linktree": {
        "label": "Linktree", "entity": "link_page", "creation": "guided_browser",
        "profile_api": "limited", "publishing": "guided",
        "human_steps": ["secure_password_entry", "email_code", "captcha"],
        "signup_url": "https://linktr.ee/register",
        "monetization": "Commerce/affiliate features are eligibility based; mainly a hub "
                        "linking every other profile.",
        "notes": "Claim the username early; it becomes the single bio link everywhere else.",
    },
    "google_business": {
        "label": "Google Business Profile", "entity": "business_profile",
        "creation": "guided_browser", "profile_api": "partial",
        "publishing": "official_api_or_guided",
        "human_steps": ["google_sign_in", "phone_verification", "identity_verification"],
        "signup_url": "https://business.google.com/create",
        "monetization": "No direct payout; value is local search/Maps discovery for a real "
                        "business or service area.",
        "notes": "Only for a real business/location/service area that meets Google rules; "
                 "verification (video/phone/postcard) is owner-only. Never create a fake "
                 "listing. Record the Maps/profile URL; the handle is a local slug only.",
    },
})
_ENTITY = {"youtube": "channel", "facebook": "page", "instagram": "profile",
           "threads": "profile", "tiktok": "profile", "pinterest": "business_profile",
           "x": "profile", "mastodon": "profile", "bluesky": "profile"}
_MONETIZATION = {
    "youtube": "Partner Program thresholds + review, then owner AdSense identity/tax/payment.",
    "facebook": "Content Monetization is invite/eligibility based; owner identity/tax/payment.",
    "instagram": "Gifts/subscriptions/badges are follower and country eligibility based.",
    "threads": "No open direct payout program; funnel/community value.",
    "tiktok": "Creator Rewards only in eligible countries with follower/view thresholds.",
    "pinterest": "No general ad share; affiliate/brand traffic value.",
    "x": "Ad revenue sharing needs Premium, verified followers and impression thresholds.",
    "mastodon": "No platform payout; donations/funnel value.",
    "bluesky": "No platform payout; funnel/community value.",
}
for _platform, _cap in CAPABILITIES.items():
    _cap.setdefault("entity", _ENTITY.get(_platform, "profile"))
    _cap.setdefault("monetization", _MONETIZATION.get(_platform, ""))
    _cap["group"] = platform_group(_platform)

_SECRET_KEY = re.compile(
    r"password|passwd|secret|token|api[_-]?key|private|credential|birth|dob|"
    r"card[_-]?number|cvv|cvc|security[_-]?code|vault", re.I)
_PAN_LIKE = re.compile(r"(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)")
_EMAIL = re.compile(r"[^@\s<>]+@[^@\s<>]+\.[^@\s<>]+")
_ENV_NAME = re.compile(r"[A-Z][A-Z0-9_]{2,80}")
_DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
SETTINGS_KEY = "platform_settings_v1"


class ProvisioningError(ValueError):
    """Invalid settings or an illegal provisioning transition."""


class DuplicateAccountError(ProvisioningError):
    """Refusing to record a second, different account for one platform."""


def _clean_text(value: object, limit: int, field: str) -> str:
    if not isinstance(value, str):
        raise ProvisioningError(f"{field} must be text")
    value = value.strip()
    if len(value) > limit or any(ord(ch) < 32 for ch in value):
        raise ProvisioningError(f"{field} is too long or contains control characters")
    return value


def _reject_secrets(value: object, path: str = "settings") -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            if _SECRET_KEY.search(str(key)) and str(key) != "secret_ref":
                raise ProvisioningError(
                    f"{path}.{key}: secrets and dates of birth are never stored; "
                    "use an environment-variable reference (secret_ref) instead")
            _reject_secrets(item, f"{path}.{key}")
    elif isinstance(value, list):
        for item in value:
            _reject_secrets(item, path)
    elif isinstance(value, str):
        digits = re.sub(r"\D", "", value)
        if _PAN_LIKE.search(value) and 13 <= len(digits) <= 19:
            raise ProvisioningError(
                f"{path}: full card numbers are never stored or imported; "
                "keep only brand + last 4 digits in the encrypted vault")


def _sanitize_detail(value: object) -> object:
    if isinstance(value, dict):
        return {str(k)[:60]: _sanitize_detail(v) for k, v in value.items()
                if not _SECRET_KEY.search(str(k))}
    if isinstance(value, list):
        return [_sanitize_detail(v) for v in value[:20]]
    if isinstance(value, str):
        return value[:300]
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return str(value)[:300]


def default_settings(owner: str = "") -> dict:
    return {
        "gmail": owner.strip().lower(),
        "brand_name": "", "brand_hint": "", "niche": "", "audience": "",
        "languages": ["en", "ar"],
        "persona": {"name": "", "description": "", "voice": "", "catchphrase": ""},
        "timezone": "Africa/Tunis",
        "schedule": {"long_form_day": "fri", "long_form_time": "17:00",
                     "short_days": ["tue", "sat"], "short_time": "18:30", "posts_per_week": 5},
        "monetization": {"goal": "", "monthly_target": 0, "currency": "USD"},
        "ai": {"provider": "none", "model": "", "secret_ref": "SOCIAL_PILOT_LLM_API_KEY",
               "base_url": "https://api.openai.com/v1"},
        "enabled_platforms": list(PLATFORMS),
        # One-click automation preferences (no secrets; Gmail code auto-fetch
        # is explicit opt-in, off by default).
        "automation": {"goal": "all", "driver": "manual",
                       "gmail_code_opt_in": False, "autofill_owner_fields": False,
                       "max_retry_attempts": 5,
                       "quiet_start": "23:00", "quiet_end": "07:00"},
    }


def _valid_time(value: object, field: str) -> str:
    text = _clean_text(value, 5, field)
    try:
        parsed = time.fromisoformat(text)
    except ValueError as exc:
        raise ProvisioningError(f"{field} must be HH:MM") from exc
    return parsed.strftime("%H:%M")


def validate_settings(data: object, *, owner: str = "") -> dict:
    """Normalize operator settings. Secrets/DOB are rejected, never persisted."""
    if not isinstance(data, dict):
        raise ProvisioningError("settings must be an object")
    _reject_secrets(data)
    merged = default_settings(owner)
    for key in merged:
        if key in data:
            merged[key] = data[key]
    unknown = set(data) - set(merged)
    if unknown:
        raise ProvisioningError(f"unknown settings fields: {', '.join(sorted(unknown))}")
    merged["gmail"] = _clean_text(merged["gmail"], 254, "gmail").lower()
    if not _EMAIL.fullmatch(merged["gmail"]):
        raise ProvisioningError("gmail must be a valid email address")
    if owner and merged["gmail"] != owner.strip().lower():
        raise ProvisioningError("gmail must match the configured dashboard owner")
    for field, limit in (("brand_name", 80), ("brand_hint", 80), ("niche", 160), ("audience", 240)):
        merged[field] = _clean_text(merged[field], limit, field)
    if not (merged["brand_name"] or merged["brand_hint"]):
        raise ProvisioningError("brand_name or brand_hint is required")
    if not merged["niche"]:
        raise ProvisioningError("niche is required")
    languages = merged["languages"]
    if (not isinstance(languages, list) or not 1 <= len(languages) <= 5
            or any(not isinstance(x, str) or not re.fullmatch(r"[a-z]{2,3}", x) for x in languages)):
        raise ProvisioningError("languages must be 1-5 ISO codes such as en, ar")
    merged["languages"] = list(dict.fromkeys(languages))
    persona = merged["persona"]
    if not isinstance(persona, dict) or set(persona) - {"name", "description", "voice", "catchphrase"}:
        raise ProvisioningError("persona may contain name, description, voice, catchphrase")
    merged["persona"] = {key: _clean_text(persona.get(key, ""), 300, f"persona.{key}")
                         for key in ("name", "description", "voice", "catchphrase")}
    merged["timezone"] = _clean_text(merged["timezone"], 64, "timezone")
    try:
        ZoneInfo(merged["timezone"])
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ProvisioningError("timezone must be an IANA name such as Africa/Tunis") from exc
    schedule = merged["schedule"]
    if not isinstance(schedule, dict):
        raise ProvisioningError("schedule must be an object")
    schedule = {**default_settings()["schedule"], **schedule}
    if schedule["long_form_day"] not in _DAYS:
        raise ProvisioningError("schedule.long_form_day must be mon..sun")
    if (not isinstance(schedule["short_days"], list) or not schedule["short_days"]
            or any(day not in _DAYS for day in schedule["short_days"])):
        raise ProvisioningError("schedule.short_days must be a non-empty list of mon..sun")
    schedule["short_days"] = list(dict.fromkeys(schedule["short_days"]))
    schedule["long_form_time"] = _valid_time(schedule["long_form_time"], "schedule.long_form_time")
    schedule["short_time"] = _valid_time(schedule["short_time"], "schedule.short_time")
    if not isinstance(schedule["posts_per_week"], int) or not 1 <= schedule["posts_per_week"] <= 35:
        raise ProvisioningError("schedule.posts_per_week must be 1-35")
    merged["schedule"] = schedule
    money = merged["monetization"]
    if not isinstance(money, dict):
        raise ProvisioningError("monetization must be an object")
    money = {**default_settings()["monetization"], **money}
    money["goal"] = _clean_text(money["goal"], 200, "monetization.goal")
    if not isinstance(money["monthly_target"], (int, float)) or not 0 <= money["monthly_target"] <= 1_000_000:
        raise ProvisioningError("monetization.monthly_target must be 0-1000000")
    money["currency"] = _clean_text(money["currency"], 3, "monetization.currency").upper()
    if not re.fullmatch(r"[A-Z]{3}", money["currency"]):
        raise ProvisioningError("monetization.currency must be a 3-letter code")
    merged["monetization"] = money
    ai = merged["ai"]
    if not isinstance(ai, dict) or set(ai) - {"provider", "model", "secret_ref", "base_url"}:
        raise ProvisioningError("ai may contain provider, model, secret_ref, base_url")
    ai = {**default_settings()["ai"], **ai}
    if ai["provider"] not in {"none", "openai-compatible"}:
        raise ProvisioningError("ai.provider must be none or openai-compatible")
    ai["model"] = _clean_text(ai["model"], 100, "ai.model")
    ai["secret_ref"] = _clean_text(ai["secret_ref"], 81, "ai.secret_ref")
    if ai["provider"] != "none" and not _ENV_NAME.fullmatch(ai["secret_ref"]):
        raise ProvisioningError("ai.secret_ref must name an environment variable, not hold a key")
    ai["base_url"] = _clean_text(ai["base_url"], 300, "ai.base_url").rstrip("/")
    parsed = urlparse(ai["base_url"])
    if parsed.username or parsed.password or (parsed.scheme != "https"
                                              and parsed.hostname not in {"127.0.0.1", "localhost", "::1"}):
        raise ProvisioningError("ai.base_url must be HTTPS (plain HTTP only for localhost), without credentials")
    merged["ai"] = ai
    enabled = merged["enabled_platforms"]
    if (not isinstance(enabled, list) or not enabled
            or any(platform not in PLATFORMS for platform in enabled)):
        raise ProvisioningError(f"enabled_platforms must be chosen from: {', '.join(PLATFORMS)}")
    merged["enabled_platforms"] = [p for p in PLATFORMS if p in enabled]
    auto = merged["automation"]
    if not isinstance(auto, dict) or set(auto) - {"goal", "driver", "gmail_code_opt_in",
                                                  "autofill_owner_fields", "max_retry_attempts",
                                                  "quiet_start", "quiet_end"}:
        raise ProvisioningError("automation may contain goal, driver, gmail_code_opt_in, "
                                "autofill_owner_fields, max_retry_attempts, quiet_start, quiet_end")
    auto = {**default_settings()["automation"], **auto}
    if auto["goal"] not in {"video", "community", "monetization", "all"}:
        raise ProvisioningError("automation.goal must be video, community, monetization or all")
    if auto["driver"] not in {"manual", "extension"}:
        raise ProvisioningError("automation.driver must be manual or extension")
    for flag in ("gmail_code_opt_in", "autofill_owner_fields"):
        if not isinstance(auto[flag], bool):
            raise ProvisioningError(f"automation.{flag} must be true or false")
    if (not isinstance(auto["max_retry_attempts"], int)
            or isinstance(auto["max_retry_attempts"], bool)
            or not 1 <= auto["max_retry_attempts"] <= 20):
        raise ProvisioningError("automation.max_retry_attempts must be 1-20")
    auto["quiet_start"] = _valid_time(auto["quiet_start"], "automation.quiet_start")
    auto["quiet_end"] = _valid_time(auto["quiet_end"], "automation.quiet_end")
    merged["automation"] = auto
    return merged


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", text.casefold()) or "creator"


def handle_candidates(settings: dict) -> list[str]:
    base = _slug(settings["brand_name"] or settings["brand_hint"])
    hint = _slug(settings["brand_hint"]) if settings["brand_hint"] else ""
    niche = _slug(settings["niche"])
    seeds = [hint, base, base + "docs", base + "hq", base + "daily", base + "official",
             niche, "watch" + base, base + "tv"]
    out: list[str] = []
    for seed in seeds:
        if seed and seed not in out:
            out.append(seed)
    return out


def valid_handle(platform: str, handle: str) -> bool:
    lo, hi, pattern = HANDLE_RULES[platform]
    return lo <= len(handle) <= hi and bool(pattern.fullmatch(handle))


def pick_handles(settings: dict) -> dict[str, dict]:
    candidates = handle_candidates(settings)
    result = {}
    for platform in PLATFORMS:
        valid = [c for c in candidates if valid_handle(platform, c)]
        if not valid:  # clip the longest seed into the platform's rules
            lo, hi, pattern = HANDLE_RULES[platform]
            clipped = re.sub(r"[^a-z0-9._-]", "", candidates[0])[:hi]
            clipped = clipped if pattern.fullmatch(clipped) else _slug(candidates[0])[:hi]
            valid = [clipped.ljust(lo, "x")[:hi]]
        result[platform] = {"handle": valid[0], "candidates": valid[:5],
                            "availability": "unverified_confirm_on_platform"}
    return result


def _clip(text: str, limit: int) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def deterministic_profile(settings: dict) -> dict:
    brand = settings["brand_name"] or settings["brand_hint"]
    persona = settings["persona"]
    host = f" Hosted by {persona['name']}." if persona["name"] else ""
    host_ar = f" يقدمها {persona['name']}." if persona["name"] else ""
    catch = f" {persona['catchphrase']}" if persona["catchphrase"] else ""
    pillars = [p.strip() for p in re.split(r"[,;،]", settings["niche"]) if p.strip()][:4]
    if len(pillars) < 3:
        pillars += [f"{settings['niche']} stories", f"{settings['niche']} explained",
                    f"{settings['niche']} questions"]
    keywords = list(dict.fromkeys(
        [_slug(brand), *[w for w in re.findall(r"[a-z0-9]+", settings["niche"].casefold()) if len(w) > 2],
         "documentary", "explained"]))[:15]
    handles = pick_handles(settings)
    platforms = {}
    for platform in PLATFORMS:
        # Brand + host first so short bio limits (TikTok/Linktree) keep the persona.
        bio_en = _clip(f"{brand}.{host} {settings['niche']} | "
                       f"{'English documentaries, Arabic subtitles.' if 'ar' in settings['languages'] else ''}{catch}",
                       BIO_LIMITS[platform])
        bio_ar = _clip(f"{brand}.{host_ar} {settings['niche']} | وثائقيات بالإنجليزية مع ترجمة عربية.",
                       BIO_LIMITS[platform])
        platforms[platform] = {
            "display_name": _clip(brand, DISPLAY_LIMITS[platform]),
            **handles[platform],
            "bio_en": bio_en, "bio_ar": bio_ar,
            "description": _clip(
                f"{brand} explores {settings['niche']}.{host} "
                f"Topics: {', '.join(pillars[:4])}.{catch}", 1000),
            "keywords": keywords,
            "category": _CATEGORIES.get(platform, "Creator"),
            "entity": CAPABILITIES[platform]["entity"],
            "group": CAPABILITIES[platform]["group"],
            "profile_picture": {"size": "800x800", "prompt": _art_prompt(settings, "profile portrait")},
            "banner": {"size": _BANNER_SIZES.get(platform, "1500x500"),
                       "prompt": _art_prompt(settings, "wide banner with safe margins")},
        }
    return {"source": "deterministic", "brand_name": brand, "pillars": pillars[:4],
            "keywords": keywords, "platforms": platforms}


def _art_prompt(settings: dict, kind: str) -> str:
    persona = settings["persona"]
    subject = persona["description"] or settings["brand_name"] or settings["brand_hint"]
    return _clip(f"Original {kind} for {settings['brand_name'] or settings['brand_hint']}: {subject}. "
                 f"Theme: {settings['niche']}. Consistent character, no text, no logos, no real people.", 400)


def generate_profile(settings: dict, cfg: Settings | None = None) -> dict:
    """AI-assisted profile generation with a deterministic fallback.

    The provider only *proposes* text; every field is re-validated and clipped
    locally, handles are re-checked against platform rules, and availability is
    never claimed without checking on the platform itself.
    """
    profile = deterministic_profile(settings)
    if cfg is None or not llm_configured(cfg):
        return profile
    system = ("You design social-media brand profiles. Answer with one JSON object only: "
              "{\"pillars\":[str],\"keywords\":[str],\"bio_en\":str,\"bio_ar\":str,"
              "\"description\":str,\"captions\":[str]}. Honest titles, no fake claims, "
              "no engagement bait.")
    user = json.dumps({key: settings[key] for key in
                       ("brand_name", "brand_hint", "niche", "audience", "languages", "persona")},
                      ensure_ascii=False)
    try:
        answer = chat_json(cfg, system, user, max_tokens=1200)
    except LLMError as exc:
        profile["llm_error"] = type(exc).__name__
        return profile
    pillars = [str(p)[:80] for p in answer.get("pillars", []) if isinstance(p, str) and p.strip()][:4]
    keywords = [str(k)[:40] for k in answer.get("keywords", []) if isinstance(k, str) and k.strip()][:15]
    if pillars:
        profile["pillars"] = pillars
    if keywords:
        profile["keywords"] = keywords
    for platform, kit in profile["platforms"].items():
        if isinstance(answer.get("bio_en"), str) and answer["bio_en"].strip():
            kit["bio_en"] = _clip(answer["bio_en"], BIO_LIMITS[platform])
        if isinstance(answer.get("bio_ar"), str) and answer["bio_ar"].strip():
            kit["bio_ar"] = _clip(answer["bio_ar"], BIO_LIMITS[platform])
        if isinstance(answer.get("description"), str) and answer["description"].strip():
            kit["description"] = _clip(answer["description"], 1000)
        kit["keywords"] = profile["keywords"]
    captions = [str(c)[:300] for c in answer.get("captions", []) if isinstance(c, str) and c.strip()][:10]
    if captions:
        profile["caption_seeds"] = captions
    profile["source"] = "llm"
    return profile


# (key, title_en, title_ar, mode) — mode: api | guided | human
_GENERIC_TASKS = [
    ("check_existing", "Check whether an account already exists for the registered Gmail",
     "تحقق مما إذا كان هناك حساب موجود لبريد Gmail المسجل", "guided"),
    ("human_verification", "Complete owner-only verification (password/CAPTCHA/code/phone)",
     "أكمل تحقق المالك فقط (كلمة المرور/CAPTCHA/الرمز/الهاتف)", "human"),
    ("profile_picture", "Upload the persona profile picture", "ارفع صورة الشخصية للبروفايل", "guided"),
    ("banner", "Upload the banner/cover artwork", "ارفع الغلاف", "guided"),
    ("bio_link", "Set display name, bio, category and website link",
     "اضبط الاسم الظاهر والنبذة والتصنيف ورابط الموقع", "guided"),
    ("pinned_intro", "Publish and pin an honest introduction post",
     "انشر وثبّت منشور تعريف صادق", "guided"),
    ("cross_links", "Link this profile from the other brand profiles",
     "اربط هذا البروفايل من بروفايلات العلامة الأخرى", "guided"),
    ("monetization_check", "Review monetization eligibility; owner completes identity/tax/payment",
     "راجع أهلية الربح؛ يكمل المالك الهوية والضرائب والدفع", "human"),
]
_PLATFORM_TASKS: dict[str, list[tuple[str, str, str, str]]] = {
    "youtube": [
        ("channel_create", "Create/select the channel on the Google account",
         "أنشئ/اختر القناة على حساب Google", "human"),
        ("api_metadata", "Apply description, keywords and banner via YouTube Data API",
         "طبّق الوصف والكلمات والغلاف عبر YouTube Data API", "api"),
        ("playlists", "Create topic playlists", "أنشئ قوائم تشغيل موضوعية", "guided"),
        ("captions", "Publish English captions and Arabic subtitles/localization",
         "انشر الترجمة الإنجليزية والعربية", "guided"),
        ("ai_disclosure", "Set AI/altered-content disclosure honestly",
         "اضبط إفصاح المحتوى المعدل/الذكاء الاصطناعي بصدق", "guided"),
    ],
    "facebook": [
        ("page_create", "Create a Page from the owner's real profile (never a fake profile)",
         "أنشئ صفحة من حساب المالك الحقيقي (لا حساب وهمي)", "human"),
        ("page_roles", "Confirm Page access/roles and link Instagram if owned",
         "أكد صلاحيات الصفحة واربط Instagram إن وجد", "guided"),
    ],
    "instagram": [
        ("creator_switch", "Switch to a Creator/professional account",
         "حوّل إلى حساب منشئ/احترافي", "guided"),
        ("mobile_link", "Add website link in the mobile app if web editing is disabled",
         "أضف رابط الموقع من تطبيق الهاتف إن كان تحرير الويب معطلاً", "human"),
        ("highlights", "Create story highlights for series/topics",
         "أنشئ قصصاً مميزة للسلاسل والموضوعات", "guided"),
    ],
    "threads": [
        ("activate_from_instagram", "Activate Threads from the Instagram identity",
         "فعّل Threads من هوية Instagram", "guided"),
    ],
    "tiktok": [
        ("creator_switch", "Switch to Creator/Business account if available",
         "حوّل إلى حساب منشئ/أعمال إن توفر", "guided"),
        ("retry_guard", "If code resend is refused, stop and retry on the scheduled backoff",
         "إذا رُفضت إعادة إرسال الرمز توقف وأعد المحاولة بعد المهلة", "guided"),
    ],
    "pinterest": [
        ("business_convert", "Convert/reuse the existing account as Business",
         "حوّل/أعد استخدام الحساب الموجود كحساب أعمال", "guided"),
        ("boards", "Create topic boards", "أنشئ لوحات موضوعية", "guided"),
        ("claim_site", "Claim the website/channel link where supported",
         "وثّق رابط الموقع/القناة حيث يدعم", "guided"),
    ],
    "x": [
        ("soft_block_guard", "If sign-up is soft-blocked, stop and retry later; do not buy Premium",
         "إذا حُظر التسجيل مؤقتاً توقف وأعد المحاولة لاحقاً؛ لا تشترِ Premium", "guided"),
    ],
    "mastodon": [
        ("instance_rules", "Choose an instance and confirm its rules fit the niche",
         "اختر خادماً وأكد ملاءمة قواعده للمجال", "human"),
        ("api_token", "Create a scoped API token and store it in the environment",
         "أنشئ رمز API محدوداً واحفظه في البيئة", "human"),
    ],
    "bluesky": [
        ("app_password", "Create an app password and store it in the environment",
         "أنشئ كلمة مرور تطبيق واحفظها في البيئة", "human"),
        ("feeds", "Create/follow topic feeds", "أنشئ/تابع خلاصات موضوعية", "guided"),
    ],
}

_PLATFORM_TASKS.update({
    "rumble": [("channel_create", "Create the channel under the account and record its URL",
                "أنشئ القناة تحت الحساب وسجّل رابطها", "guided"),
               ("verification", "Complete channel verification for monetization if eligible",
                "أكمل توثيق القناة للربح إن كنت مؤهلاً", "human")],
    "dailymotion": [("channel_claim", "Claim channel name/handle and set channel category",
                     "احجز اسم/معرّف القناة واضبط تصنيفها", "guided"),
                    ("partner_check", "Check partner monetization eligibility",
                     "تحقق من أهلية ربح الشركاء", "human")],
    "vimeo": [("custom_url", "Set the custom profile URL/handle", "اضبط رابط/معرّف البروفايل المخصص", "guided"),
              ("plan_check", "Review free upload limits before buying any plan",
               "راجع حدود الرفع المجانية قبل شراء أي خطة", "human")],
    "twitch": [("two_factor", "Enable 2FA and set stream title/category/tags",
                "فعّل التحقق بخطوتين واضبط عنوان/تصنيف/وسوم البث", "guided"),
               ("panels", "Add channel panels with schedule and cross-links",
                "أضف لوحات القناة مع الجدول والروابط", "guided"),
               ("affiliate_path", "Track Affiliate thresholds; owner does tax/payment when eligible",
                "تابع عتبات الشريك؛ يكمل المالك الضرائب والدفع عند الأهلية", "human")],
    "kick": [("two_factor", "Enable 2FA and set channel rules/moderation",
              "فعّل التحقق بخطوتين واضبط قواعد/إشراف القناة", "guided"),
             ("partner_path", "Check partner eligibility honestly; no viewbotting ever",
              "تحقق من أهلية الشريك بصدق؛ لا مشاهدات وهمية أبدًا", "human")],
    "linkedin": [("page_create", "Create the Page from the owner's real profile",
                  "أنشئ الصفحة من حساب المالك الحقيقي", "human"),
                 ("page_sections", "Complete About, website, industry and custom button",
                  "أكمل نبذة والموقع والقطاع والزر المخصص", "guided")],
    "reddit": [("username_final", "Choose the username carefully; it cannot be changed",
                "اختر اسم المستخدم بعناية؛ لا يمكن تغييره", "human"),
               ("community_rules", "Read each community's self-promo rules before posting",
                "اقرأ قواعد الترويج الذاتي لكل مجتمع قبل النشر", "guided")],
    "snapchat": [("public_profile", "Convert to a Public Profile for the brand",
                  "حوّل إلى بروفايل عام للعلامة", "guided"),
                 ("username_final", "Choose the username carefully; it cannot be changed",
                  "اختر اسم المستخدم بعناية؛ لا يمكن تغييره", "human")],
    "telegram": [("channel_create", "Create the public channel and claim t.me username",
                  "أنشئ القناة العامة واحجز معرّف t.me", "human"),
                 ("bot_publishing", "Optional: create a bot and keep its token in the environment",
                  "اختياري: أنشئ بوتًا واحفظ رمزه في البيئة", "human")],
    "discord": [("server_create", "Create the server, roles, rules and welcome channel",
                 "أنشئ الخادم والأدوار والقواعد وقناة الترحيب", "guided"),
                ("safety", "Set verification level, AutoMod and invite expiry",
                 "اضبط مستوى التحقق والإشراف التلقائي وانتهاء الدعوات", "guided")],
    "tumblr": [("blog_claim", "Claim the blog name/subdomain and theme",
                "احجز اسم/نطاق المدونة والقالب", "guided")],
    "medium": [("username_claim", "Claim the @username", "احجز معرّف @", "guided"),
               ("publication_create", "Create the brand publication and about page",
                "أنشئ منشور العلامة وصفحة التعريف", "guided"),
               ("partner_check", "Check Partner Program country/payment eligibility",
                "تحقق من أهلية بلد/دفع برنامج الشركاء", "human")],
    "substack": [("publication_create", "Create the publication and claim the subdomain",
                  "أنشئ النشرة واحجز النطاق الفرعي", "guided"),
                 ("stripe_owner", "Owner connects Stripe for paid subscriptions when ready",
                  "يربط المالك Stripe للاشتراكات المدفوعة عند الجاهزية", "human")],
    "soundcloud": [("permalink", "Set the permalink/handle and profile links",
                    "اضبط الرابط/المعرّف وروابط البروفايل", "guided"),
                   ("rights", "Upload only owned/licensed audio; check Premier eligibility",
                    "ارفع صوتًا مملوكًا/مرخصًا فقط؛ تحقق من أهلية Premier", "human")],
    "spotify_podcasters": [("show_create", "Create the show with cover art and description",
                            "أنشئ العرض مع الغلاف والوصف", "guided"),
                           ("rss_check", "Confirm RSS/distribution and record the show URL",
                            "أكد RSS/التوزيع وسجّل رابط العرض", "guided")],
    "patreon": [("page_claim", "Claim the creator page URL and set honest tiers",
                 "احجز رابط صفحة المنشئ واضبط مستويات صادقة", "guided"),
                ("payout_owner", "Owner completes identity, tax and payout setup",
                 "يكمل المالك الهوية والضرائب وإعداد الدفع", "human")],
    "kofi": [("page_claim", "Claim the page slug and set goal/tip options",
              "احجز معرّف الصفحة واضبط الهدف/الإكراميات", "guided"),
             ("payout_owner", "Owner connects Stripe/PayPal payout",
              "يربط المالك دفع Stripe/PayPal", "human")],
    "linktree": [("links_add", "Add every brand profile link in priority order",
                  "أضف روابط كل بروفايلات العلامة بترتيب الأولوية", "guided")],
    "google_business": [("eligibility", "Confirm a real business/service area meets Google rules",
                         "أكد أن عملًا/منطقة خدمة حقيقية تطابق قواعد Google", "human"),
                        ("verification", "Owner completes Google verification (video/phone/postcard)",
                         "يكمل المالك تحقق Google (فيديو/هاتف/بطاقة)", "human"),
                        ("listing_complete", "Complete categories, hours, photos and description",
                         "أكمل التصنيفات والساعات والصور والوصف", "guided")],
})

def development_plan(platform: str) -> list[dict]:
    if platform not in PLATFORMS:
        raise ProvisioningError(f"unknown platform: {platform}")
    tasks = _GENERIC_TASKS[:2] + _PLATFORM_TASKS.get(platform, []) + _GENERIC_TASKS[2:]
    return [{"key": key, "title_en": en, "title_ar": ar, "mode": mode}
            for key, en, ar, mode in tasks]


_FORMATS = {
    "youtube": "long_form_or_short", "facebook": "reel_or_post", "instagram": "reel",
    "threads": "thread", "tiktok": "short_video", "pinterest": "pin",
    "x": "post", "mastodon": "post", "bluesky": "post",
    "rumble": "long_form", "dailymotion": "long_form", "vimeo": "long_form",
    "twitch": "live_stream", "kick": "live_stream", "linkedin": "post_or_article",
    "reddit": "post", "snapchat": "spotlight_or_story", "telegram": "channel_post",
    "discord": "announcement", "tumblr": "post", "medium": "article",
    "substack": "newsletter", "soundcloud": "audio_track",
    "spotify_podcasters": "podcast_episode", "patreon": "member_post",
    "kofi": "support_post", "linktree": "link_update", "google_business": "business_post",
}
_CATEGORIES = {"youtube": "Education", "facebook": "Education", "pinterest": "Education",
               "linkedin": "Media Production", "google_business": "Media Company",
               "spotify_podcasters": "Education", "soundcloud": "Education",
               "medium": "Education", "substack": "Education"}
_BANNER_SIZES = {"youtube": "2560x1440", "twitch": "1200x480", "kick": "1920x480",
                 "linkedin": "1128x191", "reddit": "1920x384", "discord": "960x540",
                 "spotify_podcasters": "3000x3000", "soundcloud": "2480x520",
                 "google_business": "1080x608"}


def generate_calendar(settings: dict, profile: dict, *, start: date | None = None,
                      days: int = 30) -> list[dict]:
    """A 30-day cross-posting calendar anchored to the operator's schedule."""
    if not 1 <= days <= 62:
        raise ProvisioningError("days must be 1-62")
    tz = ZoneInfo(settings["timezone"])
    start = start or (datetime.now(tz).date() + timedelta(days=1))
    enabled = settings["enabled_platforms"]
    pillars = profile.get("pillars") or [settings["niche"]]
    seeds = profile.get("caption_seeds") or []
    brand = settings["brand_name"] or settings["brand_hint"]
    hashtags = ["#" + _slug(k) for k in profile.get("keywords", [])[:5] if _slug(k)]
    rows = []
    for offset in range(days):
        day = start + timedelta(days=offset)
        weekday = _DAYS[day.weekday()]
        schedule = settings["schedule"]
        if weekday == schedule["long_form_day"] and "youtube" in enabled:
            platform, when = "youtube", schedule["long_form_time"]
        elif weekday in schedule["short_days"]:
            shorts = [p for p in ("tiktok", "instagram", "youtube", "threads") if p in enabled]
            platform = shorts[offset % len(shorts)] if shorts else enabled[offset % len(enabled)]
            when = schedule["short_time"]
        else:
            platform = enabled[offset % len(enabled)]
            when = schedule["short_time"]
        pillar = pillars[offset % len(pillars)]
        caption_en = seeds[offset % len(seeds)] if seeds else (
            f"{pillar}: a new {brand} story. What should we explore next?")
        hour, minute = (int(part) for part in when.split(":"))
        moment = datetime.combine(day, time(hour, minute), tzinfo=tz)
        rows.append({
            "day_offset": offset, "date": day.isoformat(), "platform": platform,
            "format": _FORMATS[platform], "pillar": pillar,
            "title": _clip(f"{pillar} — {brand}", 100),
            "caption_en": _clip(caption_en, 300),
            "caption_ar": _clip(f"{pillar}: قصة جديدة من {brand}. ما الموضوع التالي؟", 300),
            "hashtags": hashtags, "scheduled_at": moment.isoformat(),
            "timezone": settings["timezone"], "status": "draft",
        })
    return rows


def _now() -> datetime:
    return datetime.now(timezone.utc)


class ProvisioningStore:
    """SQLite-backed provisioning state. Audit details are secret-stripped."""

    def __init__(self, queue: Queue):
        self.q = queue

    # -- settings ---------------------------------------------------------
    def load_settings(self, owner: str = "") -> dict:
        raw = self.q.get_profile(SETTINGS_KEY)
        if not raw:
            return default_settings(owner)
        try:
            return validate_settings(json.loads(raw), owner=owner)
        except (ValueError, TypeError):
            return default_settings(owner)

    def save_settings(self, data: object, *, owner: str = "") -> dict:
        settings = validate_settings(data, owner=owner)
        self.q.set_profile(SETTINGS_KEY, json.dumps(settings, ensure_ascii=False))
        self.ensure_platforms(settings)
        return settings

    # -- rows -------------------------------------------------------------
    def ensure_platforms(self, settings: dict) -> None:
        with self.q.connect() as db:
            for platform in settings["enabled_platforms"]:
                db.execute("INSERT OR IGNORE INTO provisioning_accounts(platform,status) VALUES(?,?)",
                           (platform, "not_started"))
                for index, task in enumerate(development_plan(platform)):
                    db.execute(
                        "INSERT INTO provisioning_tasks(platform,task_key,title_en,title_ar,mode,sort) "
                        "VALUES(?,?,?,?,?,?) ON CONFLICT(platform,task_key) DO UPDATE SET "
                        "title_en=excluded.title_en,title_ar=excluded.title_ar,mode=excluded.mode,"
                        "sort=excluded.sort",
                        (platform, task["key"], task["title_en"], task["title_ar"], task["mode"], index))

    def _row(self, platform: str) -> dict:
        if platform not in PLATFORMS:
            raise ProvisioningError(f"unknown platform: {platform}")
        with self.q.connect() as db:
            row = db.execute("SELECT * FROM provisioning_accounts WHERE platform=?",
                             (platform,)).fetchone()
        if row is None:
            raise ProvisioningError(f"platform is not enabled: {platform}")
        return dict(row)

    def _audit(self, db, platform: str, event: str, detail: object = None) -> None:
        db.execute("INSERT INTO provisioning_audit(platform,event,detail) VALUES(?,?,?)",
                   (platform, event[:80],
                    json.dumps(_sanitize_detail(detail or {}), ensure_ascii=False)[:2000]))

    def board(self, settings: dict | None = None) -> dict:
        if settings is not None:
            self.ensure_platforms(settings)
        with self.q.connect() as db:
            accounts = [dict(r) for r in db.execute(
                "SELECT * FROM provisioning_accounts ORDER BY platform")]
            tasks = [dict(r) for r in db.execute(
                "SELECT * FROM provisioning_tasks ORDER BY platform,sort")]
            audit = [dict(r) for r in db.execute(
                "SELECT * FROM provisioning_audit ORDER BY id DESC LIMIT 50")]
            calendar = [dict(r) for r in db.execute(
                "SELECT * FROM content_calendar ORDER BY day_offset,id LIMIT 100")]
        by_platform: dict[str, list[dict]] = {}
        for task in tasks:
            by_platform.setdefault(task["platform"], []).append(task)
        platforms = []
        for account in accounts:
            generated = account.pop("generated_json", None)
            account["generated"] = json.loads(generated) if generated else None
            account["capability"] = CAPABILITIES[account["platform"]]
            account["tasks"] = by_platform.get(account["platform"], [])
            platforms.append(account)
        for row in calendar:
            row["hashtags"] = json.loads(row["hashtags"] or "[]")
        for event in audit:
            try:
                event["detail"] = json.loads(event["detail"] or "{}")
            except ValueError:
                event["detail"] = {}
        return {"platforms": platforms, "calendar": calendar, "audit": audit,
                "summary": self.summary()}

    def get(self, platform: str) -> dict:
        board = self.board()
        for account in board["platforms"]:
            if account["platform"] == platform:
                return account
        raise ProvisioningError(f"platform is not enabled: {platform}")

    # -- state machine ------------------------------------------------------
    def transition(self, platform: str, to_status: str, *, blocker_code: str = "",
                   blocker_detail: str = "", detail: object = None) -> dict:
        if to_status not in STATUSES:
            raise ProvisioningError(f"unknown status: {to_status}")
        row = self._row(platform)
        current = row["status"]
        if to_status != current and to_status not in TRANSITIONS[current]:
            raise ProvisioningError(f"illegal transition {current} -> {to_status} for {platform}")
        attempts = int(row["attempt_count"] or 0)
        next_retry = row["next_retry_at"]
        if to_status in {"blocked", "failed"}:
            attempts += 1
            delay = min(60 * (2 ** min(attempts, 5)), 1440)
            next_retry = (_now() + timedelta(minutes=delay)).isoformat()
        elif to_status in {"checking_existing", "creating", "profile_setup", "ready"}:
            next_retry = None
        with self.q.connect() as db:
            db.execute(
                "UPDATE provisioning_accounts SET status=?,blocker_code=?,blocker_detail=?,"
                "attempt_count=?,next_retry_at=?,updated_at=CURRENT_TIMESTAMP WHERE platform=?",
                (to_status, blocker_code[:80], blocker_detail[:500], attempts, next_retry, platform))
            self._audit(db, platform, "transition",
                        {"from": current, "to": to_status, "blocker_code": blocker_code,
                         "detail": detail})
        return self.get(platform)

    def retry(self, platform: str, *, force: bool = False) -> dict:
        row = self._row(platform)
        if row["status"] not in {"blocked", "failed"}:
            raise ProvisioningError("only blocked or failed platforms can be retried")
        if row["next_retry_at"] and not force:
            due = datetime.fromisoformat(row["next_retry_at"])
            if due > _now():
                raise ProvisioningError(f"retry is scheduled after {row['next_retry_at']}")
        return self.transition(platform, "checking_existing", detail={"retry": True, "force": force})

    # -- identity / existing accounts --------------------------------------
    def record_identity(self, platform: str, handle: str, profile_url: str = "", *,
                        existing: bool = False) -> dict:
        handle = handle.strip().lstrip("@")
        if not handle or len(handle) > 253 or any(ord(c) < 32 for c in handle):
            raise ProvisioningError("handle is required")
        if profile_url:
            parsed = urlparse(profile_url)
            if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
                raise ProvisioningError("profile_url must be an HTTPS URL without credentials")
        row = self._row(platform)
        if row["handle"] and row["handle"].casefold() != handle.casefold() \
                and row["status"] in {"profile_setup", "ready"}:
            raise DuplicateAccountError(
                f"{platform} already records @{row['handle']}; refusing a second account @{handle}")
        with self.q.connect() as db:
            clash = db.execute(
                "SELECT target FROM accounts WHERE platform=? AND target<>? LIMIT 1",
                (platform, handle)).fetchone()
            if clash and existing:
                raise DuplicateAccountError(
                    f"{platform} registry already pins a different account; reconcile it first")
            status = row["status"]
            if status in {"not_started", "checking_existing", "needs_human_verification",
                          "creating", "blocked", "failed"}:
                status = "profile_setup"
            db.execute(
                "UPDATE provisioning_accounts SET handle=?,profile_url=?,existing_account=?,"
                "status=?,blocker_code='',blocker_detail='',next_retry_at=NULL,"
                "updated_at=CURRENT_TIMESTAMP WHERE platform=?",
                (handle, profile_url, int(existing or row["existing_account"]), status, platform))
            self._audit(db, platform, "existing_account_recorded" if existing else "identity_recorded",
                        {"handle": handle, "profile_url": profile_url})
        return self.get(platform)

    def mark_existing(self, platform: str, handle: str, profile_url: str = "") -> dict:
        return self.record_identity(platform, handle, profile_url, existing=True)

    def confirm_human_step(self, platform: str, task_key: str = "human_verification",
                           *, next_status: str = "creating") -> dict:
        if next_status not in {"creating", "profile_setup"}:
            raise ProvisioningError("next_status must be creating or profile_setup")
        self.set_task(platform, task_key, True)
        row = self._row(platform)
        if row["status"] == "needs_human_verification":
            return self.transition(platform, next_status, detail={"human_step": task_key})
        with self.q.connect() as db:
            self._audit(db, platform, "human_step_confirmed", {"task_key": task_key})
        return self.get(platform)

    def set_task(self, platform: str, task_key: str, done: bool) -> dict:
        self._row(platform)
        with self.q.connect() as db:
            changed = db.execute(
                "UPDATE provisioning_tasks SET status=?,done_at=CASE WHEN ? THEN CURRENT_TIMESTAMP END "
                "WHERE platform=? AND task_key=?",
                ("done" if done else "pending", int(done), platform, task_key)).rowcount
            if not changed:
                raise ProvisioningError(f"unknown task {task_key} for {platform}")
            self._audit(db, platform, "task_done" if done else "task_reopened", {"task_key": task_key})
        return self.get(platform)

    # -- summary / export / import (secret-free) ---------------------------
    def summary(self) -> dict:
        with self.q.connect() as db:
            accounts = [dict(r) for r in db.execute(
                "SELECT platform,status,blocker_code,next_retry_at FROM provisioning_accounts")]
        by_status: dict[str, int] = {}
        by_group: dict[str, dict[str, int]] = {}
        retries = []
        for account in accounts:
            by_status[account["status"]] = by_status.get(account["status"], 0) + 1
            group = platform_group(account["platform"])
            bucket = by_group.setdefault(group, {"total": 0, "ready": 0, "blocked": 0})
            bucket["total"] += 1
            if account["status"] == "ready":
                bucket["ready"] += 1
            if account["status"] in {"blocked", "failed"}:
                bucket["blocked"] += 1
            if account["next_retry_at"]:
                retries.append({"platform": account["platform"],
                                "next_retry_at": account["next_retry_at"],
                                "blocker_code": account["blocker_code"]})
        retries.sort(key=lambda row: row["next_retry_at"])
        return {"total": len(accounts), "by_status": by_status, "by_group": by_group,
                "ready": by_status.get("ready", 0),
                "blocked": by_status.get("blocked", 0) + by_status.get("failed", 0),
                "next_retries": retries}

    def export_state(self, owner: str = "") -> dict:
        """Portable provisioning state. Contains no passwords, keys or codes."""
        board = self.board()
        return {
            "version": 1, "exported_at": _now().isoformat(),
            "settings": self.load_settings(owner),
            "accounts": [{
                "platform": a["platform"], "status": a["status"], "handle": a["handle"],
                "profile_url": a["profile_url"],
                "existing_account": bool(a["existing_account"]),
                "blocker_code": a["blocker_code"], "blocker_detail": a["blocker_detail"],
                "attempt_count": a["attempt_count"], "next_retry_at": a["next_retry_at"],
                "generated": a["generated"],
                "tasks_done": [t["task_key"] for t in a["tasks"] if t["status"] == "done"],
            } for a in board["platforms"]],
            "calendar": board["calendar"],
        }

    def import_state(self, data: object, *, owner: str = "") -> dict:
        """Restore an export. Secrets/DOB anywhere in the payload are rejected."""
        if not isinstance(data, dict) or data.get("version") != 1:
            raise ProvisioningError("import payload must be a version 1 provisioning export")
        _reject_secrets(data, "import")
        accounts = data.get("accounts", [])
        if not isinstance(accounts, list) or len(accounts) > len(PLATFORMS):
            raise ProvisioningError("import accounts must be a list of known platforms")
        settings = validate_settings(data.get("settings", {}), owner=owner)
        wanted = [a.get("platform") for a in accounts if isinstance(a, dict)]
        if any(platform not in PLATFORMS for platform in wanted) \
                or len(set(wanted)) != len(wanted):
            raise ProvisioningError("import accounts contain unknown or duplicate platforms")
        settings["enabled_platforms"] = [p for p in PLATFORMS
                                         if p in set(settings["enabled_platforms"]) | set(wanted)]
        self.save_settings(settings, owner=owner)
        imported = 0
        for account in accounts:
            platform = account["platform"]
            status = account.get("status", "not_started")
            if status not in STATUSES:
                raise ProvisioningError(f"unknown status for {platform}: {status}")
            handle = str(account.get("handle", "") or "")
            if handle:
                self.record_identity(platform, handle,
                                     str(account.get("profile_url", "") or ""),
                                     existing=bool(account.get("existing_account")))
            generated = account.get("generated")
            with self.q.connect() as db:
                db.execute(
                    "UPDATE provisioning_accounts SET status=?,blocker_code=?,blocker_detail=?,"
                    "attempt_count=?,next_retry_at=?,generated_json=COALESCE(?,generated_json),"
                    "updated_at=CURRENT_TIMESTAMP WHERE platform=?",
                    (status, str(account.get("blocker_code", ""))[:80],
                     str(account.get("blocker_detail", ""))[:500],
                     max(0, min(int(account.get("attempt_count", 0) or 0), 1000)),
                     account.get("next_retry_at") or None,
                     json.dumps(generated, ensure_ascii=False)[:20000]
                     if isinstance(generated, dict) else None, platform))
            for task_key in account.get("tasks_done", []) or []:
                try:
                    self.set_task(platform, str(task_key), True)
                except ProvisioningError:
                    continue  # task lists evolve; unknown keys are skipped, not fatal
            imported += 1
        with self.q.connect() as db:
            self._audit(db, "all", "state_imported", {"accounts": imported})
        return {"imported": imported, "summary": self.summary()}

    # -- generation ---------------------------------------------------------
    def generate(self, settings: dict, cfg: Settings | None = None, *,
                 start: date | None = None) -> dict:
        self.ensure_platforms(settings)
        profile = generate_profile(settings, cfg)
        calendar = generate_calendar(settings, profile, start=start)
        with self.q.connect() as db:
            for platform in settings["enabled_platforms"]:
                kit = profile["platforms"][platform]
                db.execute(
                    "UPDATE provisioning_accounts SET generated_json=?,"
                    "handle=CASE WHEN handle='' THEN ? ELSE handle END,"
                    "updated_at=CURRENT_TIMESTAMP WHERE platform=?",
                    (json.dumps(kit, ensure_ascii=False), kit["handle"], platform))
                self._audit(db, platform, "profile_generated", {"source": profile["source"]})
            db.execute("DELETE FROM content_calendar WHERE status='draft'")
            for row in calendar:
                db.execute(
                    "INSERT INTO content_calendar(day_offset,date,platform,format,pillar,title,"
                    "caption_en,caption_ar,hashtags,scheduled_at,timezone,status) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                    (row["day_offset"], row["date"], row["platform"], row["format"], row["pillar"],
                     row["title"], row["caption_en"], row["caption_ar"],
                     json.dumps(row["hashtags"], ensure_ascii=False), row["scheduled_at"],
                     row["timezone"], row["status"]))
        return {"profile": profile, "calendar": calendar}
