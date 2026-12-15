import json
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime

import pytest

from social_pilot import web
from social_pilot.automation import (
    AutomationEngine,
    in_quiet_hours,
    next_allowed_time,
    parse_official_notifications,
    preset_platforms,
    validate_wizard,
)
from social_pilot.config import Settings
from social_pilot.provisioning import ProvisioningError, ProvisioningStore, validate_settings
from social_pilot.provisioning_runner import ProvisioningRunner
from social_pilot.queue import Queue
from social_pilot.vault import OwnerVault

OWNER = "creator@example.com"
BASE = "http://127.0.0.1:7860"
NOON = datetime(2026, 12, 15, 11, 0, tzinfo=timezone.utc)  # 12:00 Africa/Tunis


def make_settings(platforms=("instagram", "threads", "x"), **automation):
    return validate_settings({
        "gmail": OWNER, "brand_name": "STONE & SIGNAL",
        "brand_hint": "StoneSignalDocs", "niche": "ancient mysteries, lost cities",
        "languages": ["en", "ar"], "timezone": "Africa/Tunis",
        "persona": {"name": "Kairo", "description": "archivist", "voice": "deep",
                    "catchphrase": "Every stone remembers."},
        "enabled_platforms": list(platforms),
        "automation": {"goal": "all", "driver": "manual",
                       "gmail_code_opt_in": False, "autofill_owner_fields": False,
                       "max_retry_attempts": 5, "quiet_start": "23:00",
                       "quiet_end": "07:00", **automation},
    }, owner=OWNER)


@pytest.fixture
def engine(tmp_path, monkeypatch):
    monkeypatch.setenv("SOCIAL_PILOT_VAULT_PASSPHRASE", "correct horse battery staple")
    q = Queue(tmp_path)
    store = ProvisioningStore(q)
    cfg = make_settings()
    store.save_settings(cfg, owner=OWNER)
    return AutomationEngine(q, store, ProvisioningRunner(q, store),
                            OwnerVault(q)), store, cfg


class FakeDriver:
    name = "fake"

    def __init__(self, outcomes=None, fill=True):
        self.outcomes = outcomes or {}
        self.fill = fill
        self.filled_secrets = []
        self.filled_codes = []

    def execute(self, step, context):
        outcome = self.outcomes.get((context["platform"], step["step_key"]))
        if outcome:
            return outcome
        if step["kind"] == "checkpoint":
            return {"outcome": "checkpoint",
                    "checkpoint": step["step_key"].removeprefix("checkpoint_")}
        return {"outcome": "done", "detail": {"url": context["signup_url"]}}

    def fill_secrets(self, platform, url, values):
        self.filled_secrets.append((platform, url, sorted(values)))
        return {"outcome": "done" if self.fill else "blocked"}

    def fill_code(self, platform, url, code):
        self.filled_codes.append((platform, url, code))
        return {"outcome": "done" if self.fill else "checkpoint",
                "checkpoint": "email_code"}


class FakeGmail:
    def __init__(self, messages):
        self.messages = messages

    def search_messages(self, query, limit=20):
        return {"messages": [{"id": str(i), "from": m["from"],
                              "subject": m["subject"], "date": m["date"]}
                             for i, m in enumerate(self.messages)]}

    def message_summary(self, message_id):
        return self.messages[int(message_id)]


def code_mail(sender="no-reply@mail.instagram.com", code="123456", when=None):
    return {"from": sender, "subject": "Your Instagram verification code",
            "body_text": f"Your verification code is {code}.",
            "date": format_datetime(when or datetime.now(timezone.utc))}


# -- wizard / presets / readiness -------------------------------------------
def test_wizard_presets_and_validation():
    wizard = validate_wizard({"preset": "video", "settings": {
        "gmail": OWNER, "brand_name": "STONE & SIGNAL", "niche": "mysteries"}},
        owner=OWNER)
    assert wizard["enabled_platforms"] == preset_platforms("video")
    assert "youtube" in wizard["enabled_platforms"]
    assert "patreon" not in wizard["enabled_platforms"]
    assert wizard["settings"]["automation"]["goal"] == "video"
    assert set(preset_platforms("all")) == set(wizard["settings"]["enabled_platforms"]) | set(
        preset_platforms("all")) - set(wizard["enabled_platforms"])
    assert len(preset_platforms("all")) == 28
    with pytest.raises(ProvisioningError):
        validate_wizard({"preset": "everything", "settings": {
            "gmail": OWNER, "brand_name": "X", "niche": "y"}}, owner=OWNER)
    with pytest.raises(ProvisioningError):  # PAN in vault rejected
        validate_wizard({"settings": {"gmail": OWNER, "brand_name": "X",
                                      "niche": "y"},
                         "vault": {"payment": {"brand": "visa",
                                               "last4": "4111111111111111"}}},
                        owner=OWNER)
    with pytest.raises(ProvisioningError):  # secret in settings rejected
        validate_wizard({"settings": {"gmail": OWNER, "brand_name": "X",
                                      "niche": "y", "password": "hunter2"}},
                        owner=OWNER)


def test_readiness_checklist_has_no_secrets(engine):
    eng, _, cfg = engine
    ready = eng.readiness(cfg, gmail_probe=lambda: True,
                          extension_probe=lambda: False, environ={})
    items = {i["key"]: i for i in ready["items"]}
    assert ready["ready"] is True
    assert items["gmail_imap"]["ok"] is True
    assert items["extension"]["ok"] is False
    assert items["vault"]["ok"] is False
    assert items["gmail_code_opt_in"]["ok"] is False
    assert "correct horse" not in json.dumps(ready)


# -- run-all sequencing -------------------------------------------------------
def test_run_all_pauses_per_platform_and_continues(engine):
    eng, store, cfg = engine
    driver = FakeDriver({("x", "prefill"): {
        "outcome": "blocked", "blocker_code": "platform_soft_block",
        "instruction_en": "Something went wrong. Please try again later."}})
    result = eng.run_all(cfg, driver=driver, now=NOON)
    states = {r["platform"]: r for r in result["results"]}
    assert states["instagram"]["state"] == "paused_checkpoint"
    assert states["instagram"]["checkpoint"] == "password"
    assert states["threads"]["state"] == "paused_checkpoint"  # confirm
    assert states["x"]["state"] == "blocked"  # blocked does not stop others
    assert states["x"]["next_retry_at"]
    progress = result["progress"]
    assert progress["percent_ready"] == 0
    assert [q["platform"] for q in progress["checkpoint_queue"]] == [
        "instagram", "threads"]  # password before confirm
    assert progress["estimated_human_actions"] > 0
    assert any(n["event"] == "automation_run_all_started"
               for n in progress["notifications"])


def test_resume_confirms_and_continues_all(engine):
    eng, store, cfg = engine
    driver = FakeDriver()
    eng.run_all(cfg, driver=driver, now=NOON)
    result = eng.resume("threads", cfg, handle="stoneandsignaldocs",
                        profile_url="https://www.threads.com/@stoneandsignaldocs",
                        driver=driver, now=NOON)
    assert result["result"]["state"] == "completed"
    assert store.get("threads")["handle"] == "stoneandsignaldocs"
    # Instagram was re-driven and is still waiting at its password checkpoint.
    assert {r["platform"]: r["state"] for r in result["continued"]}[
        "instagram"] == "paused_checkpoint"


def test_vault_autofill_only_when_confirmed(engine):
    eng, store, cfg = engine
    eng.vault.save_profile({
        "phone": "+21612345678",
        "address": {"full_name": "Looma", "street": "1 Rue", "city": "Tunis",
                    "region": "", "postal_code": "1000", "country": "TN"},
        "password_policy": {"mode": "generate", "length": 20, "symbols": True},
        "payment": {"brand": "visa", "last4": "4242", "exp_month": 12,
                    "exp_year": 2030, "cardholder_name": "Looma"}})
    cfg = make_settings(platforms=("bluesky",))  # password, email_code
    store.save_settings(cfg, owner=OWNER)
    driver = FakeDriver()
    result = eng.run_all(cfg, driver=driver, now=NOON)  # not confirmed
    assert result["results"][0]["checkpoint"] == "password"
    assert driver.filled_secrets == []
    result = eng.run_all(cfg, driver=driver, confirm_autofill=True, now=NOON)
    # Password auto-filled from vault; email_code still human (no Gmail opt-in).
    assert driver.filled_secrets and driver.filled_secrets[0][0] == "bluesky"
    assert "password" in driver.filled_secrets[0][2]
    assert result["results"][0]["checkpoint"] == "email_code"
    assert "4242" not in json.dumps(result)


# -- Gmail opt-in -------------------------------------------------------------
def test_gmail_code_auto_fill_requires_opt_in(engine):
    eng, store, cfg = engine
    cfg = make_settings(platforms=("bluesky",), gmail_code_opt_in=False,
                        autofill_owner_fields=True)
    store.save_settings(cfg, owner=OWNER)
    eng.vault.save_profile({
        "phone": "+21612345678", "address": {"full_name": "Looma"},
        "password_policy": {"mode": "generate", "length": 16, "symbols": False},
        "payment": {}})
    gmail = FakeGmail([code_mail("no-reply@bsky.app", "654321")])
    driver = FakeDriver()
    result = eng.run_all(cfg, driver=driver, gmail_source=gmail, now=NOON)
    assert result["results"][0]["checkpoint"] == "email_code"
    assert driver.filled_codes == []  # opt-in off: confirm flow unchanged

    cfg = make_settings(platforms=("bluesky",), gmail_code_opt_in=True,
                        autofill_owner_fields=True)
    store.save_settings(cfg, owner=OWNER)
    result = eng.run_all(cfg, driver=driver, gmail_source=gmail, now=NOON)
    assert driver.filled_codes[0][2] == "654321"
    assert result["results"][0]["state"] == "completed"
    assert "654321" not in json.dumps(result)  # code never persisted/returned
    assert "654321" not in json.dumps(store.export_state(OWNER))
    assert "654321" not in json.dumps(store.board(cfg)["audit"])


def test_gmail_code_ignores_non_official_and_stale(engine):
    eng, store, cfg = engine
    cfg = make_settings(platforms=("bluesky",), gmail_code_opt_in=True,
                        autofill_owner_fields=True)
    store.save_settings(cfg, owner=OWNER)
    eng.vault.save_profile({
        "phone": "+21612345678", "address": {"full_name": "Looma"},
        "password_policy": {"mode": "generate", "length": 16, "symbols": False},
        "payment": {}})
    stale = datetime.now(timezone.utc) - timedelta(hours=2)
    gmail = FakeGmail([code_mail("evil@example.com", "111111"),
                       code_mail("no-reply@bsky.app", "222222", when=stale)])
    driver = FakeDriver()
    result = eng.run_all(cfg, driver=driver, gmail_source=gmail, now=NOON)
    assert result["results"][0]["checkpoint"] == "email_code"
    assert driver.filled_codes == []


def test_official_notifications_classified_without_bodies():
    gmail = FakeGmail([
        {"from": "no-reply@mail.instagram.com", "subject": "Welcome to Instagram",
         "body_text": "secret body 123456", "date": "today"},
        {"from": "spam@example.com", "subject": "Welcome winner",
         "body_text": "x", "date": "today"},
    ])
    events = parse_official_notifications(gmail, "instagram")
    assert events == [{"platform": "instagram", "kind": "welcome",
                       "sender_domain": "mail.instagram.com", "date": "today"}]
    assert parse_official_notifications(gmail, "telegram") == []


# -- retry scheduler / quiet hours -------------------------------------------
def test_quiet_hours_and_next_allowed(engine):
    _, _, cfg = engine
    night = datetime(2026, 12, 15, 23, 30, tzinfo=timezone.utc)  # 00:30 Tunis
    assert in_quiet_hours(cfg, night) is True
    assert in_quiet_hours(cfg, NOON) is False
    allowed = next_allowed_time(cfg, night)
    assert allowed.hour == 6  # 07:00 Africa/Tunis == 06:00 UTC
    assert in_quiet_hours(cfg, allowed) is False


def test_retry_due_respects_backoff_quiet_and_max(engine):
    eng, store, cfg = engine
    cfg = make_settings(platforms=("x",), max_retry_attempts=1)
    store.save_settings(cfg, owner=OWNER)
    driver = FakeDriver({("x", "prefill"): {
        "outcome": "blocked", "blocker_code": "platform_soft_block",
        "instruction_en": "try again later"}})
    eng.run_all(cfg, driver=driver, now=NOON)
    # Backoff not yet due.
    result = eng.retry_due(cfg, driver=FakeDriver(), now=NOON)
    assert result["retried"] == []
    assert result["deferred"][0]["reason"] in {"backoff", "max_retry_attempts"}
    # Due but max attempts reached (attempt_count=1, max=1).
    later = NOON + timedelta(days=2)
    result = eng.retry_due(cfg, driver=FakeDriver(), now=later)
    assert result["retried"] == []
    assert result["deferred"][0]["reason"] == "max_retry_attempts"

    cfg = make_settings(platforms=("x",), max_retry_attempts=5)
    store.save_settings(cfg, owner=OWNER)
    night = datetime(2026, 12, 17, 23, 30, tzinfo=timezone.utc)
    result = eng.retry_due(cfg, driver=FakeDriver(), now=night)
    assert result["retried"] == []
    assert result["deferred"][0]["reason"] == "quiet_hours"
    # Due, daytime: retries and pauses at first checkpoint.
    result = eng.retry_due(cfg, driver=FakeDriver(),
                           now=datetime(2026, 12, 18, 11, 0,
                                        tzinfo=timezone.utc))
    assert result["retried"][0]["state"] == "paused_checkpoint"


def test_progress_percent_ready(engine):
    eng, store, cfg = engine
    store.ensure_platforms(cfg)
    store.record_identity("threads", "stoneandsignaldocs",
                          "https://www.threads.com/@stoneandsignaldocs")
    for task in store.get("threads")["tasks"]:
        store.set_task("threads", task["task_key"], True)
    store.transition("threads", "ready")
    progress = eng.progress(cfg)
    assert progress["ready"] == 1 and progress["enabled"] == 3
    assert progress["percent_ready"] == 33


def test_export_and_audit_secret_free_after_run_all(engine):
    eng, store, cfg = engine
    eng.run_all(cfg, driver=FakeDriver(), now=NOON)
    exported = json.dumps(store.export_state(OWNER))
    audit = json.dumps(store.board(cfg)["audit"])
    for secret in ("correct horse", "password123"):
        assert secret not in exported and secret not in audit
    assert store.export_state(OWNER)["settings"]["automation"][
        "gmail_code_opt_in"] is False


# -- web API ------------------------------------------------------------------
def test_automation_api_and_dashboard(tmp_path, monkeypatch):
    monkeypatch.setenv("SOCIAL_PILOT_VAULT_PASSPHRASE", "correct horse battery staple")
    cfg = Settings(home=tmp_path, owner=OWNER)
    app = web.create_app(cfg, secret="test-secret")
    app.config.update(TESTING=True)
    client = app.test_client()
    with client.session_transaction(base_url=BASE) as session:
        session["owner"] = OWNER
        session["csrf"] = "localtest"
    wizard = client.post("/api/v1/automation/wizard", json={
        "preset": "community",
        "settings": {"gmail": OWNER, "brand_name": "STONE & SIGNAL",
                     "niche": "ancient mysteries",
                     "automation": {"goal": "community", "driver": "manual"}},
    }, base_url=BASE)
    assert wizard.status_code == 200, wizard.get_data(as_text=True)
    assert "reddit" in wizard.get_json()["settings"]["enabled_platforms"]
    plan = client.get("/api/v1/automation/plan", base_url=BASE)
    assert plan.status_code == 200
    assert plan.get_json()["readiness"]["ready"] is True
    started = client.post("/api/v1/automation/start", json={},
                          base_url=BASE)
    assert started.status_code == 200, started.get_data(as_text=True)
    states = {r["platform"]: r["state"]
              for r in started.get_json()["results"]}
    assert states["youtube"] == "paused_checkpoint"  # confirm checkpoint
    status = client.get("/api/v1/automation/status", base_url=BASE)
    assert status.get_json()["progress"]["checkpoint_queue"]
    retry = client.post("/api/v1/automation/retry-due", json={},
                        base_url=BASE)
    assert retry.status_code == 200
    page = client.get("/provisioning", base_url=BASE)
    assert page.status_code == 200
    assert b"One-click automation" in page.data
    assert b"gmail_code_opt_in" in page.data
