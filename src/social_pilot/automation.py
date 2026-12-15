"""One-click automation over settings-driven provisioning.

Everything is driven by the Gmail + settings the operator entered once
(brand/niche/persona/timezone/schedule/AI provider, encrypted vault,
platform preset). ``AutomationEngine.run_all`` sequentially advances every
enabled platform through every non-human step, pauses only at owner
checkpoints (password when not vault-filled, CAPTCHA, SMS/phone, date of
birth, identity/tax/payment), auto-resumes after checkpoint confirmation,
continues to the next platform while one is blocked, and schedules
exponential-backoff retries that respect max attempts and quiet hours.

Gmail verification-code automation is explicit opt-in
(``automation.gmail_code_opt_in``): when enabled, the code is fetched only
from the platform's official sender domains, only recent mail, filled
transiently on the official domain via the extension driver, and never
stored or logged. When off, the confirm-first flow is unchanged.

Safety is unchanged: no CAPTCHA solving/bypass, no fake or duplicate
accounts, no plaintext secrets, no full card number/CVV, stop on
soft-block, official API profile setup only behind the existing live
gates, guided development tasks marked done only after verification.
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from .config import Settings
from .provisioning import (
    CAPABILITIES,
    PLATFORMS,
    ProvisioningError,
    ProvisioningStore,
    _sanitize_detail,
    default_settings,
    validate_settings,
)
from .provisioning_runner import (
    PLATFORM_CHECKPOINTS,
    SENDER_DOMAINS,
    ProvisioningRunner,
    _sender_domain,
    fetch_verification_code,
    make_driver,
)
from .queue import Queue
from .vault import OwnerVault, validate_profile

# Recommended platform presets by operator goal (order = PLATFORMS order).
PRESETS: dict[str, tuple[str, ...]] = {
    "video": ("youtube", "tiktok", "instagram", "facebook", "rumble",
              "dailymotion", "vimeo", "twitch", "kick", "snapchat"),
    "community": ("youtube", "instagram", "threads", "facebook", "x",
                  "reddit", "telegram", "discord", "mastodon", "bluesky",
                  "linkedin", "tumblr"),
    "monetization": ("youtube", "facebook", "instagram", "tiktok", "twitch",
                     "patreon", "kofi", "substack", "medium", "linktree",
                     "spotify_podcasters", "soundcloud"),
    "all": PLATFORMS,
}
# Checkpoint queue order: quick owner actions first, identity/payment last.
_CHECKPOINT_PRIORITY = {"email_code": 0, "password": 1, "confirm": 2,
                        "existing_account": 3, "captcha": 4, "dob": 5,
                        "phone": 6, "sms_code": 7, "identity": 8}
_NOTIFICATION_HINTS = (
    ("welcome", re.compile(r"welcome|account created|your channel|مرحب", re.I)),
    ("verify", re.compile(r"verify|confirm your|verification|تحقق|تأكيد", re.I)),
    ("blocked", re.compile(r"suspended|disabled|blocked|unusual activity|حظر|تعليق", re.I)),
    ("security", re.compile(r"security alert|new sign|password changed|تنبيه أمني", re.I)),
)


def preset_platforms(goal: str) -> list[str]:
    if goal not in PRESETS:
        raise ProvisioningError(f"goal must be one of: {', '.join(PRESETS)}")
    chosen = set(PRESETS[goal])
    return [p for p in PLATFORMS if p in chosen]


def validate_wizard(payload: object, *, owner: str = "") -> dict:
    """Normalize the single onboarding entry: settings + preset + vault.

    Accepts ``{"settings": {...}, "preset": "video", "vault": {...}}`` or a
    flat settings object. The vault profile is validated (PAN/CVV rejected)
    but returned separately so the caller saves it encrypted; it is never
    merged into settings or exports.
    """
    if not isinstance(payload, dict):
        raise ProvisioningError("wizard payload must be an object")
    raw_settings = payload.get("settings", payload)
    if not isinstance(raw_settings, dict):
        raise ProvisioningError("wizard settings must be an object")
    raw_settings = dict(raw_settings)
    preset = str(payload.get("preset") or
                 (raw_settings.get("automation") or {}).get("goal") or "all")
    platforms = preset_platforms(preset)
    if "enabled_platforms" not in raw_settings:
        raw_settings["enabled_platforms"] = platforms
    automation = dict(raw_settings.get("automation") or {})
    automation.setdefault("goal", preset)
    raw_settings["automation"] = automation
    settings = validate_settings(raw_settings, owner=owner)
    vault_profile = None
    if payload.get("vault") is not None:
        vault_profile = validate_profile(payload["vault"])
    return {"settings": settings, "preset": preset,
            "enabled_platforms": settings["enabled_platforms"],
            "vault_profile": vault_profile}


def in_quiet_hours(settings: dict, now: datetime) -> bool:
    """True when ``now`` falls in the operator's quiet window (local tz)."""
    auto = settings.get("automation") or {}
    start = time.fromisoformat(auto.get("quiet_start", "23:00"))
    end = time.fromisoformat(auto.get("quiet_end", "07:00"))
    if start == end:
        return False
    local = now.astimezone(ZoneInfo(settings.get("timezone", "UTC"))).time()
    if start < end:
        return start <= local < end
    return local >= start or local < end


def next_allowed_time(settings: dict, now: datetime) -> datetime:
    """Earliest moment >= now outside quiet hours (UTC)."""
    if not in_quiet_hours(settings, now):
        return now
    tz = ZoneInfo(settings.get("timezone", "UTC"))
    auto = settings.get("automation") or {}
    end = time.fromisoformat(auto.get("quiet_end", "07:00"))
    local = now.astimezone(tz)
    candidate = datetime.combine(local.date(), end, tzinfo=tz)
    if candidate <= local:
        candidate += timedelta(days=1)
    return candidate.astimezone(timezone.utc)


def parse_official_notifications(source, platform: str, *,
                                 limit: int = 5) -> list[dict]:
    """Classify recent Gmail mail from the platform's official senders only.

    Returns event kinds (welcome/verify/blocked/security/other) with sender
    and date; bodies and any codes are never returned or stored.
    """
    if platform not in PLATFORMS:
        raise ProvisioningError(f"unknown platform: {platform}")
    domains = SENDER_DOMAINS[platform]
    if not domains:
        return []
    query = "in:inbox newer_than:7d from:(" + " OR ".join(domains) + ")"
    events = []
    for summary in source.search_messages(query, limit=limit).get("messages", []):
        domain = _sender_domain(str(summary.get("from", "")))
        if not any(domain == d or domain.endswith("." + d) for d in domains):
            continue  # never read mail from other senders
        subject = str(summary.get("subject", ""))[:200]
        kind = next((name for name, pattern in _NOTIFICATION_HINTS
                     if pattern.search(subject)), "other")
        events.append({"platform": platform, "kind": kind,
                       "sender_domain": domain,
                       "date": str(summary.get("date", ""))[:64]})
    return events


class AutomationEngine:
    """One-click run-all / resume / retry-due over the provisioning runner."""

    def __init__(self, queue: Queue, store: ProvisioningStore | None = None,
                 runner: ProvisioningRunner | None = None,
                 vault: OwnerVault | None = None,
                 cfg: Settings | None = None):
        self.q = queue
        self.store = store or ProvisioningStore(queue)
        self.runner = runner or ProvisioningRunner(queue, self.store)
        self.vault = vault or OwnerVault(queue)
        self.cfg = cfg

    # -- helpers -----------------------------------------------------------
    def _audit(self, platform: str, event: str, detail: object = None) -> None:
        with self.q.connect() as db:
            db.execute("INSERT INTO provisioning_audit(platform,event,detail) VALUES(?,?,?)",
                       (platform, event[:80],
                        json.dumps(_sanitize_detail(detail or {}),
                                   ensure_ascii=False)[:2000]))

    def _settings(self, settings: dict | None, *, strict: bool = True) -> dict:
        owner = self.cfg.owner if self.cfg else ""
        candidate = settings or self.store.load_settings(owner)
        try:
            return validate_settings(candidate, owner=owner)
        except ProvisioningError:
            if strict:
                raise
            # Dashboard/progress must render before onboarding is complete.
            merged = default_settings(owner)
            if isinstance(candidate, dict):
                for key in merged:
                    if key in candidate:
                        merged[key] = candidate[key]
            merged["automation"] = {**default_settings()["automation"],
                                    **(merged.get("automation") or {})}
            return merged

    def readiness(self, settings: dict | None = None, *,
                  gmail_probe=None, extension_probe=None,
                  environ: dict | None = None) -> dict:
        """Readiness checklist without exposing any secret value."""
        settings = self._settings(settings, strict=False)
        environ = os.environ if environ is None else environ
        ai = settings["ai"]
        vault_status = self.vault.status()
        gmail_ok = None
        if gmail_probe is not None:
            try:
                gmail_ok = bool(gmail_probe())
            except Exception:
                gmail_ok = False
        extension_ok = None
        if extension_probe is not None:
            try:
                extension_ok = bool(extension_probe())
            except Exception:
                extension_ok = False
        items = [
            {"key": "gmail_identity", "ok": bool(settings["gmail"]),
             "required": True,
             "detail_en": f"Registered Gmail: {settings['gmail']}",
             "detail_ar": f"بريد Gmail المسجل: {settings['gmail']}"},
            {"key": "gmail_imap", "ok": gmail_ok, "required": False,
             "detail_en": "Gmail IMAP reachable" if gmail_ok else
                          "Gmail IMAP not probed or unreachable; code fetch needs it",
             "detail_ar": "Gmail IMAP متاح" if gmail_ok else
                          "Gmail IMAP غير مفحوص أو غير متاح؛ جلب الرمز يحتاجه"},
            {"key": "ai_provider",
             "ok": ai["provider"] == "none" or bool(environ.get(ai["secret_ref"])),
             "required": False,
             "detail_en": ("Deterministic profile generation (no AI key needed)"
                           if ai["provider"] == "none" else
                           f"AI key env {ai['secret_ref']}: "
                           f"{'present' if environ.get(ai['secret_ref']) else 'missing'}"),
             "detail_ar": "توليد حتمي للبروفايلات (لا حاجة لمفتاح ذكاء اصطناعي)"
                          if ai["provider"] == "none" else
                          f"متغير مفتاح الذكاء الاصطناعي {ai['secret_ref']}"},
            {"key": "vault", "ok": bool(vault_status["unlocked"]),
             "required": False,
             "detail_en": ("Vault unlocked; owner fields can auto-fill"
                           if vault_status["unlocked"] else
                           "Vault locked/not configured; password/phone stay manual"),
             "detail_ar": "الخزنة مفتوحة؛ حقول المالك تُملأ تلقائيًا"
                          if vault_status["unlocked"] else
                          "الخزنة مقفلة/غير مهيأة؛ كلمة المرور والهاتف يدويان"},
            {"key": "extension", "ok": extension_ok, "required": False,
             "detail_en": "Chrome extension connected" if extension_ok else
                          "Chrome extension not probed/connected; manual driver still works",
             "detail_ar": "إضافة Chrome متصلة" if extension_ok else
                          "إضافة Chrome غير مفحوصة/متصلة؛ السائق اليدوي يعمل"},
            {"key": "platforms", "ok": bool(settings["enabled_platforms"]),
             "required": True,
             "detail_en": f"{len(settings['enabled_platforms'])} platforms enabled "
                          f"(goal: {settings['automation']['goal']})",
             "detail_ar": f"{len(settings['enabled_platforms'])} منصة مفعلة"},
            {"key": "gmail_code_opt_in",
             "ok": bool(settings["automation"]["gmail_code_opt_in"]),
             "required": False,
             "detail_en": "Gmail code auto-fetch+fill opted in"
                          if settings["automation"]["gmail_code_opt_in"] else
                          "Gmail code auto-fetch off; confirm-first flow applies",
             "detail_ar": "جلب وملء رمز Gmail التلقائي مفعّل بالاختيار"
                          if settings["automation"]["gmail_code_opt_in"] else
                          "جلب رمز Gmail التلقائي متوقف؛ التأكيد أولًا"},
        ]
        return {"ready": all(i["ok"] for i in items if i["required"]),
                "items": items, "settings": settings}

    def plan(self, settings: dict | None = None) -> dict:
        """Ordered one-click plan: steps, checkpoints, human-action estimate."""
        settings = self._settings(settings, strict=False)
        self.store.ensure_platforms(settings)
        platforms = []
        for platform in settings["enabled_platforms"]:
            account = self.store.get(platform)
            run = self.runner.latest_run(platform)
            if run:
                remaining = [s for s in run["steps"]
                             if s["status"] in {"pending", "paused", "running"}]
                checkpoints = [s["step_key"].removeprefix("checkpoint_")
                               for s in remaining if s["kind"] == "checkpoint"]
            else:
                checkpoints = list(PLATFORM_CHECKPOINTS[platform])
            platforms.append({
                "platform": platform, "label": CAPABILITIES[platform]["label"],
                "status": account["status"],
                "run_status": run["status"] if run else None,
                "checkpoints": checkpoints,
                "estimated_human_actions": 0 if account["status"] == "ready"
                                           else len(checkpoints),
                "next_retry_at": account["next_retry_at"],
                "attempt_count": account["attempt_count"],
            })
        return {"goal": settings["automation"]["goal"],
                "driver": settings["automation"]["driver"],
                "gmail_code_opt_in": settings["automation"]["gmail_code_opt_in"],
                "platforms": platforms,
                "estimated_human_actions": sum(p["estimated_human_actions"]
                                               for p in platforms)}

    # -- checkpoint auto-resolution (opt-in / confirmed only) --------------
    def _try_auto_checkpoint(self, platform: str, settings: dict, run: dict,
                             driver, gmail_source) -> bool:
        """Resolve a paused checkpoint automatically when legitimately allowed.

        password/phone: vault unlocked + operator confirmed auto-fill for
        this run (``autofill_owner_fields`` setting or run-all confirm) +
        driver can fill on the official domain. email_code: explicit Gmail
        opt-in + official-sender code + driver code fill. Everything else
        (CAPTCHA, SMS, DOB, identity, confirm, existing) stays human.
        """
        checkpoint = run.get("checkpoint", "")
        auto = settings["automation"]
        url = CAPABILITIES[platform]["signup_url"]
        try:
            if checkpoint in {"password", "phone"}:
                if not auto["autofill_owner_fields"] or not hasattr(driver, "fill_secrets"):
                    return False
                values = self.vault.fill_values(platform, url, confirm=True)
                result = driver.fill_secrets(platform, url, values)
                if result.get("outcome") != "done":
                    return False
            elif checkpoint == "email_code":
                if (not auto["gmail_code_opt_in"] or gmail_source is None
                        or not hasattr(driver, "fill_code")):
                    return False
                found = fetch_verification_code(gmail_source, platform,
                                                operator_confirmed=True)
                if found is None:
                    return False
                result = driver.fill_code(platform, url, found.code)
                if result.get("outcome") != "done":
                    return False
            else:
                return False
        except ProvisioningError:
            return False
        self.runner.confirm_checkpoint(platform, settings)
        self._audit(platform, "automation_checkpoint_auto",
                    {"checkpoint": checkpoint, "run_id": run["id"]})
        return True

    def _official_api_setup(self, platform: str, account: dict) -> dict:
        """Verify official-API profile setup behind existing live gates.

        Only Mastodon/Bluesky/YouTube have API layers here; without the
        live gate + pinned credentials nothing is called and no task is
        marked done. Guided tasks are never auto-completed unverified.
        """
        if platform not in {"mastodon", "bluesky", "youtube"}:
            return {"platform": platform, "state": "guided_only"}
        if self.cfg is None or not self.cfg.live:
            return {"platform": platform, "state": "live_gate_off"}
        verified = False
        try:
            if platform == "mastodon":
                from .mastodon import MastodonPublisher
                verified = MastodonPublisher(self.cfg)._ready(
                    self.cfg.mastodon_account_id)
            elif platform == "bluesky":
                from .bluesky import BlueskyPublisher
                verified = BlueskyPublisher(self.cfg)._ready(self.cfg.bluesky_did)
            else:
                from .youtube_setup import setup_status
                verified = setup_status(self.q, self.cfg).get("state") in {
                    "applied", "already_current", "already_applied"}
        except Exception:
            verified = False
        if verified:
            for task in account["tasks"]:
                if task["mode"] == "api" and task["status"] != "done":
                    self.store.set_task(platform, task["task_key"], True)
            self._audit(platform, "automation_api_verified", {})
        return {"platform": platform,
                "state": "verified" if verified else "not_verified"}

    def _drive_platform(self, platform: str, settings: dict, driver,
                        gmail_source, *, now: datetime) -> dict:
        """Advance one platform until checkpoint/block/completion."""
        account = self.store.get(platform)
        if account["status"] == "ready":
            return {"platform": platform, "state": "ready", "skipped": True}
        # Persisted run driver must be manual|extension even when a test or
        # embedding driver object executes the steps.
        driver_label = getattr(driver, "name", "manual")
        if driver_label not in {"manual", "extension"}:
            driver_label = settings["automation"]["driver"]
        run = self.runner.latest_run(platform)
        if run and run["status"] in {"blocked", "failed"}:
            auto = settings["automation"]
            if int(account["attempt_count"] or 0) >= auto["max_retry_attempts"]:
                return {"platform": platform, "state": "blocked",
                        "skipped": True, "reason": "max_retry_attempts"}
            due = run.get("next_retry_at") or account.get("next_retry_at")
            if due and datetime.fromisoformat(due) > now:
                return {"platform": platform, "state": "blocked",
                        "skipped": True, "reason": "backoff", "next_retry_at": due}
            if in_quiet_hours(settings, now):
                return {"platform": platform, "state": "blocked",
                        "skipped": True, "reason": "quiet_hours",
                        "next_retry_at": next_allowed_time(settings, now).isoformat()}
            # Due/quiet/max already checked above against `now`.
            run = self.runner.retry(platform, settings, force=True,
                                    driver=driver_label)
        if run is None or run["status"] == "completed":
            if account["status"] == "ready":
                return {"platform": platform, "state": "ready", "skipped": True}
            run = self.runner.start(platform, settings, driver=driver_label)
        for _ in range(64):  # bounded: steps per platform are < 16
            run = self.runner.latest_run(platform)
            if run["status"] == "paused_checkpoint":
                if self._try_auto_checkpoint(platform, settings, run, driver,
                                             gmail_source):
                    continue
                return {"platform": platform, "state": "paused_checkpoint",
                        "checkpoint": run["checkpoint"],
                        "instruction_en": run["instruction_en"],
                        "instruction_ar": run["instruction_ar"]}
            if run["status"] in {"blocked", "failed"}:
                return {"platform": platform, "state": run["status"],
                        "blocker_code": run["blocker_code"],
                        "next_retry_at": run["next_retry_at"]}
            if run["status"] == "completed":
                break
            run = self.runner.advance(platform, settings, driver=driver)
        account = self.store.get(platform)
        api = self._official_api_setup(platform, account)
        return {"platform": platform, "state": "completed",
                "account_status": account["status"], "api_setup": api,
                "pending_tasks": [t["task_key"] for t in account["tasks"]
                                  if t["status"] != "done"]}

    # -- one-click operations ----------------------------------------------
    def run_all(self, settings: dict | None = None, *, driver=None,
                gmail_source=None, confirm_autofill: bool = False,
                now: datetime | None = None) -> dict:
        """Sequentially drive every enabled platform; never stop at one block."""
        settings = self._settings(settings)
        if confirm_autofill:
            settings = validate_settings(
                {**settings, "automation": {**settings["automation"],
                                            "autofill_owner_fields": True}},
                owner=self.cfg.owner if self.cfg else "")
        now = now or datetime.now(timezone.utc)
        self.store.ensure_platforms(settings)
        if any(not self.store.get(p)["generated"]
               for p in settings["enabled_platforms"]):
            self.store.generate(settings, self.cfg)
        driver = driver or make_driver(settings["automation"]["driver"])
        self._audit("all", "automation_run_all_started",
                    {"platforms": len(settings["enabled_platforms"]),
                     "driver": getattr(driver, "name", "manual"),
                     "gmail_code_opt_in": settings["automation"]["gmail_code_opt_in"]})
        results = []
        for platform in settings["enabled_platforms"]:
            try:
                results.append(self._drive_platform(
                    platform, settings, driver, gmail_source, now=now))
            except ProvisioningError as exc:
                results.append({"platform": platform, "state": "error",
                                "error": str(exc)[:300]})
        self._audit("all", "automation_run_all_finished",
                    {"states": {r["state"]: sum(1 for x in results
                                                if x["state"] == r["state"])
                                for r in results}})
        return {"results": results, "progress": self.progress(settings)}

    def resume(self, platform: str, settings: dict | None = None, *,
               handle: str = "", profile_url: str = "",
               existing: bool = False, driver=None, gmail_source=None,
               continue_all: bool = True,
               now: datetime | None = None) -> dict:
        """Confirm one checkpoint, then auto-continue (this + rest if asked)."""
        settings = self._settings(settings)
        self.store.ensure_platforms(settings)
        self.runner.confirm_checkpoint(platform, settings, handle=handle,
                                       profile_url=profile_url,
                                       existing=existing)
        self._audit(platform, "automation_resumed", {"handle": handle})
        driver = driver or make_driver(settings["automation"]["driver"])
        now = now or datetime.now(timezone.utc)
        first = self._drive_platform(platform, settings, driver,
                                     gmail_source, now=now)
        rest = []
        if continue_all:
            for other in settings["enabled_platforms"]:
                if other == platform:
                    continue
                try:
                    rest.append(self._drive_platform(
                        other, settings, driver, gmail_source, now=now))
                except ProvisioningError as exc:
                    rest.append({"platform": other, "state": "error",
                                 "error": str(exc)[:300]})
        return {"platform": platform, "result": first, "continued": rest,
                "progress": self.progress(settings)}

    def retry_due(self, settings: dict | None = None, *, driver=None,
                  gmail_source=None, now: datetime | None = None) -> dict:
        """Retry only due blocked/failed platforms, respecting quiet hours."""
        settings = self._settings(settings)
        now = now or datetime.now(timezone.utc)
        self.store.ensure_platforms(settings)
        driver = driver or make_driver(settings["automation"]["driver"])
        retried, deferred = [], []
        for platform in settings["enabled_platforms"]:
            account = self.store.get(platform)
            run = self.runner.latest_run(platform)
            if not run or run["status"] not in {"blocked", "failed"}:
                continue
            if int(account["attempt_count"] or 0) >= \
                    settings["automation"]["max_retry_attempts"]:
                deferred.append({"platform": platform,
                                 "reason": "max_retry_attempts"})
                continue
            due = run.get("next_retry_at") or account.get("next_retry_at")
            if due and datetime.fromisoformat(due) > now:
                deferred.append({"platform": platform, "reason": "backoff",
                                 "next_retry_at": due})
                continue
            if in_quiet_hours(settings, now):
                deferred.append({"platform": platform, "reason": "quiet_hours",
                                 "next_retry_at":
                                     next_allowed_time(settings, now).isoformat()})
                continue
            retried.append(self._drive_platform(platform, settings, driver,
                                                gmail_source, now=now))
        self._audit("all", "automation_retry_due",
                    {"retried": len(retried), "deferred": len(deferred)})
        return {"retried": retried, "deferred": deferred,
                "progress": self.progress(settings)}

    def progress(self, settings: dict | None = None) -> dict:
        """Overall % ready, checkpoint queue, human estimate, notifications."""
        settings = self._settings(settings, strict=False)
        self.store.ensure_platforms(settings)
        plan = self.plan(settings)
        enabled = settings["enabled_platforms"]
        ready = sum(1 for p in plan["platforms"] if p["status"] == "ready")
        queue = []
        for entry in plan["platforms"]:
            run = self.runner.latest_run(entry["platform"])
            if run and run["status"] == "paused_checkpoint":
                queue.append({"platform": entry["platform"],
                              "checkpoint": run["checkpoint"],
                              "instruction_en": run["instruction_en"],
                              "instruction_ar": run["instruction_ar"]})
        queue.sort(key=lambda item: (
            _CHECKPOINT_PRIORITY.get(item["checkpoint"], 99),
            enabled.index(item["platform"])))
        with self.q.connect() as db:
            notifications = [dict(r) for r in db.execute(
                "SELECT platform,event,detail,created FROM provisioning_audit "
                "WHERE event LIKE 'automation_%' ORDER BY id DESC LIMIT 50")]
        for note in notifications:
            try:
                note["detail"] = json.loads(note["detail"] or "{}")
            except ValueError:
                note["detail"] = {}
        return {"enabled": len(enabled), "ready": ready,
                "percent_ready": round(100 * ready / len(enabled)) if enabled else 0,
                "platforms": plan["platforms"],
                "checkpoint_queue": queue,
                "estimated_human_actions": plan["estimated_human_actions"],
                "notifications": notifications,
                "summary": self.store.summary()}
