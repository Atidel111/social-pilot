import json
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime

import pytest

from social_pilot import web
from social_pilot.config import Settings
from social_pilot.provisioning import ProvisioningError, ProvisioningStore, validate_settings
from social_pilot.provisioning_runner import (
    ManualDriver,
    ProvisioningRunner,
    build_steps,
    detect_page_state,
    extract_code,
    fetch_verification_code,
)
from social_pilot.queue import Queue

OWNER = "creator@example.com"
BASE = "http://127.0.0.1:7860"


def settings():
    return validate_settings({
        "gmail": OWNER, "brand_name": "STONE & SIGNAL", "brand_hint": "StoneSignalDocs",
        "niche": "ancient mysteries, lost cities", "languages": ["en", "ar"],
        "persona": {"name": "Kairo", "description": "archivist", "voice": "deep",
                    "catchphrase": "Every stone remembers."},
        "timezone": "Africa/Tunis",
    }, owner=OWNER)


@pytest.fixture
def runner(tmp_path):
    q = Queue(tmp_path)
    store = ProvisioningStore(q)
    cfg = settings()
    store.save_settings(cfg, owner=OWNER)
    store.generate(cfg)
    return ProvisioningRunner(q, store), store, cfg


class FakeDriver:
    name = "fake"

    def __init__(self, outcomes=None):
        self.outcomes = outcomes or {}
        self.seen = []

    def execute(self, step, context):
        self.seen.append((step["step_key"], dict(context)))
        outcome = self.outcomes.get(step["step_key"])
        if outcome:
            return outcome
        if step["kind"] == "checkpoint":
            return {"outcome": "checkpoint",
                    "checkpoint": step["step_key"].removeprefix("checkpoint_")}
        return {"outcome": "done", "detail": {"url": context["signup_url"]}}


def test_steps_cover_all_platforms_with_checkpoints(runner):
    _, store, cfg = runner
    for platform in cfg["enabled_platforms"]:
        steps = build_steps(platform, cfg, store.get(platform)["generated"])
        kinds = [s["kind"] for s in steps]
        assert kinds[:3] == ["check_existing", "open_signup", "prefill"]
        assert kinds[-2:] == ["verify_profile", "profile_setup"]
        assert "checkpoint" in kinds
        assert all("password" not in json.dumps(s).casefold() or "never" in s["instruction_en"]
                   for s in steps if s["kind"] == "prefill")


def test_runner_pauses_at_checkpoint_and_resumes(runner):
    run_store, store, cfg = runner
    driver = FakeDriver()
    run = run_store.start("instagram", cfg)
    assert run["status"] == "running"
    for _ in range(4):
        run = run_store.advance("instagram", cfg, driver=driver)
    assert run["status"] == "paused_checkpoint" and run["checkpoint"] == "password"
    assert store.get("instagram")["status"] == "needs_human_verification"
    with pytest.raises(ProvisioningError):
        run_store.advance("instagram", cfg, driver=driver)
    run = run_store.confirm_checkpoint("instagram", cfg)
    assert run["status"] == "running"
    # Remaining checkpoints: captcha, email_code.
    for _ in range(2):
        run = run_store.advance("instagram", cfg, driver=driver)
        assert run["status"] == "paused_checkpoint"
        run = run_store.confirm_checkpoint(
            "instagram", cfg, handle="stoneandsignaldocs",
            profile_url="https://www.instagram.com/stoneandsignaldocs/")
    run = run_store.advance("instagram", cfg, driver=driver)  # verify_profile
    run = run_store.advance("instagram", cfg, driver=driver)  # profile_setup
    assert run["status"] == "completed"
    assert store.get("instagram")["handle"] == "stoneandsignaldocs"
    assert [s["status"] for s in run["steps"]] == ["done"] * len(run["steps"])


def test_existing_account_skips_creation(runner):
    run_store, store, cfg = runner
    store.mark_existing("pinterest", "stoneandsignaldocs",
                        "https://www.pinterest.com/stoneandsignaldocs/")
    run_store.start("pinterest", cfg)
    run = run_store.advance("pinterest", cfg, driver=ManualDriver())
    assert run["current"]["kind"] == "verify_profile"
    assert any(s["status"] == "skipped" for s in run["steps"])


def test_soft_block_stops_with_backoff_and_retry(runner):
    run_store, store, cfg = runner
    driver = FakeDriver({"prefill": {"outcome": "blocked",
                                     "blocker_code": "platform_soft_block",
                                     "instruction_en": "Something went wrong. Please try again later."}})
    run_store.start("x", cfg)
    run_store.advance("x", cfg, driver=driver)
    run_store.advance("x", cfg, driver=driver)
    run = run_store.advance("x", cfg, driver=driver)
    assert run["status"] == "blocked" and run["next_retry_at"]
    assert store.get("x")["status"] == "blocked"
    with pytest.raises(ProvisioningError):
        run_store.retry("x", cfg)
    run = run_store.retry("x", cfg, force=True)
    assert run["status"] == "running" and run["current"]["step_key"] == "prefill"


def test_pause_and_audit_has_no_secrets(runner, tmp_path):
    run_store, store, cfg = runner
    run_store.start("tiktok", cfg)
    assert run_store.pause("tiktok")["status"] == "paused_operator"
    audit = json.dumps(store.board()["audit"])
    assert "password" not in audit.casefold() or "checkpoint" in audit
    assert b"hunter2" not in (tmp_path / "queue.sqlite3").read_bytes()


def test_detect_page_state():
    assert detect_page_state("Deja vu! That email's taken.") == "existing"
    assert detect_page_state("Sorry, please try using a different method to sign up") == "blocked"
    assert detect_page_state("I'm not a robot") == "captcha"
    assert detect_page_state("Welcome") == "ok"


class FakeMailbox:
    def __init__(self, messages):
        self.messages = messages
        self.queries = []

    def search_messages(self, query, limit=20):
        self.queries.append(query)
        return {"messages": [{"id": str(i), "from": m["from"]}
                             for i, m in enumerate(self.messages)]}

    def message_summary(self, message_id):
        return self.messages[int(message_id)]


def mail(sender, subject, body, when):
    return {"from": sender, "subject": subject, "body_text": body,
            "date": format_datetime(when)}


def test_gmail_code_official_sender_only_and_transient():
    now = datetime.now(timezone.utc)
    box = FakeMailbox([
        mail("Evil <x@evil.example>", "Your verification code is 111111", "code 111111", now),
        mail("TikTok <noreply@account.tiktok.com>", "123456 is your verification code",
             "enter this code in TikTok: 123456", now - timedelta(minutes=2)),
        mail("TikTok <noreply@account.tiktok.com>", "999999 is your verification code",
             "code 999999", now - timedelta(hours=3)),
    ])
    with pytest.raises(ProvisioningError):
        fetch_verification_code(box, "tiktok", operator_confirmed=False, now=now)
    found = fetch_verification_code(box, "tiktok", operator_confirmed=True, now=now)
    assert found.code == "123456" and "account.tiktok.com" in box.queries[-1]
    assert extract_code("hello", "no digits here") is None
    with pytest.raises(ProvisioningError):
        fetch_verification_code(box, "mastodon", operator_confirmed=True, now=now)


@pytest.fixture
def client(tmp_path):
    cfg = Settings(tmp_path, owner=OWNER)
    app = web.create_app(cfg, secret="test-secret")
    app.testing = True
    return app.test_client()


def test_dashboard_and_api_run_controls(client):
    with client.session_transaction(base_url=BASE) as session:
        session["owner"] = OWNER
        session["csrf"] = "localtest"
    assert client.put("/api/v1/platform-settings", base_url=BASE,
                      json={"settings": settings()}).status_code == 200
    client.post("/api/v1/provisioning/generate", base_url=BASE, json={})
    started = client.post("/api/v1/provisioning/instagram/action", base_url=BASE,
                          json={"action": "run_start", "driver": "manual"})
    assert started.status_code == 200
    assert started.json["platform"]["run"]["status"] == "running"
    for _ in range(4):
        advanced = client.post("/api/v1/provisioning/instagram/action", base_url=BASE,
                               json={"action": "run_advance", "driver": "manual"})
    assert advanced.json["platform"]["run"]["checkpoint"] == "password"
    page = client.get("/provisioning", base_url=BASE)
    assert b"Automatic provisioning run" in page.data and b"paused_checkpoint" in page.data
    confirmed = client.post("/api/v1/provisioning/instagram/action", base_url=BASE,
                            json={"action": "run_confirm"})
    assert confirmed.json["platform"]["run"]["status"] == "running"
    # Code fetch requires explicit confirmation and never runs unconfirmed.
    refused = client.post("/api/v1/provisioning/instagram/code", base_url=BASE, json={})
    assert refused.status_code == 400
