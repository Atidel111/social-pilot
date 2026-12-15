import json
from datetime import date
from unittest.mock import Mock

import pytest

from social_pilot import provisioning, web
from social_pilot.config import Settings
from social_pilot.provisioning import (
    PLATFORMS,
    DuplicateAccountError,
    ProvisioningError,
    ProvisioningStore,
    development_plan,
    generate_calendar,
    generate_profile,
    valid_handle,
    validate_settings,
)
from social_pilot.queue import Queue

OWNER = "creator@example.com"
BASE = "http://127.0.0.1:7860"


def settings(**overrides):
    data = {
        "gmail": OWNER, "brand_name": "STONE & SIGNAL", "brand_hint": "StoneSignalDocs",
        "niche": "ancient mysteries, lost cities, underground worlds",
        "audience": "documentary viewers", "languages": ["en", "ar"],
        "persona": {"name": "Kairo", "description": "charcoal-basalt archivist",
                    "voice": "deep measured English", "catchphrase": "Every stone remembers."},
        "timezone": "Africa/Tunis",
        "enabled_platforms": list(PLATFORMS),
    }
    data.update(overrides)
    return validate_settings(data, owner=OWNER)


@pytest.fixture
def store(tmp_path):
    return ProvisioningStore(Queue(tmp_path))


def test_settings_validation_and_secret_rejection():
    cfg = settings()
    assert cfg["enabled_platforms"] == list(PLATFORMS)
    assert cfg["ai"]["secret_ref"] == "SOCIAL_PILOT_LLM_API_KEY"
    for bad in ({"password": "hunter2"}, {"birthdate": "2000-01-01"},
                {"ai": {"provider": "openai-compatible", "api_key": "sk-live"}},
                {"persona": {"name": "x", "dob": "2000-01-01"}}):
        with pytest.raises(ProvisioningError):
            validate_settings({**cfg, **bad}, owner=OWNER)
    with pytest.raises(ProvisioningError):
        settings(gmail="other@example.com")
    with pytest.raises(ProvisioningError):
        settings(timezone="Not/AZone")
    with pytest.raises(ProvisioningError):
        settings(enabled_platforms=["myspace"])
    with pytest.raises(ProvisioningError):
        settings(ai={"provider": "openai-compatible", "secret_ref": "sk-not-a-variable"})


def test_no_secret_or_dob_persistence(store, tmp_path):
    store.save_settings(settings(), owner=OWNER)
    raw = (tmp_path / "queue.sqlite3").read_bytes()
    assert b"hunter2" not in raw and b"birthdate" not in raw
    # Legacy web_inputs birthdate is scrubbed on Queue open.
    q = Queue(tmp_path)
    q.set_profile("web_inputs", json.dumps({"brand": "x", "birthdate": "2000-12-12"}))
    Queue(tmp_path)
    assert "2000-12-12" not in (q.get_profile("web_inputs") or "")


def test_state_machine_backoff_and_audit_sanitization(store):
    store.save_settings(settings(), owner=OWNER)
    assert store.get("tiktok")["status"] == "not_started"
    with pytest.raises(ProvisioningError):
        store.transition("tiktok", "ready")
    store.transition("tiktok", "checking_existing")
    store.transition("tiktok", "needs_human_verification")
    account = store.confirm_human_step("tiktok")
    assert account["status"] == "creating"
    assert next(t for t in account["tasks"] if t["task_key"] == "human_verification")["status"] == "done"
    blocked = store.transition("tiktok", "blocked", blocker_code="code_resend_refused",
                               blocker_detail="Something went wrong. Please try again later.",
                               detail={"password": "hunter2", "note": "resend refused"})
    assert blocked["attempt_count"] == 1 and blocked["next_retry_at"]
    with pytest.raises(ProvisioningError):
        store.retry("tiktok")
    assert store.retry("tiktok", force=True)["status"] == "checking_existing"
    audit = json.dumps(store.board()["audit"])
    assert "hunter2" not in audit and "resend refused" in audit


def test_existing_account_guard_prevents_duplicates(store):
    store.save_settings(settings(), owner=OWNER)
    account = store.mark_existing("pinterest", "stoneandsignaldocs",
                                  "https://www.pinterest.com/stoneandsignaldocs/")
    assert account["existing_account"] == 1 and account["status"] == "profile_setup"
    with pytest.raises(DuplicateAccountError):
        store.record_identity("pinterest", "anotherhandle")
    with pytest.raises(ProvisioningError):
        store.record_identity("x", "StoneSignalDocs", "http://x.com/StoneSignalDocs")


def test_deterministic_profile_handles_bios_and_plan():
    profile = generate_profile(settings())
    assert profile["source"] == "deterministic"
    assert set(profile["platforms"]) == set(PLATFORMS)
    for platform, kit in profile["platforms"].items():
        assert valid_handle(platform, kit["handle"]), (platform, kit["handle"])
        assert kit["availability"] == "unverified_confirm_on_platform"
        assert len(kit["bio_en"]) <= provisioning.BIO_LIMITS[platform]
        assert "Kairo" in kit["bio_en"] or platform == "tiktok"
        assert kit["profile_picture"]["size"] == "800x800"
    assert profile["platforms"]["x"]["handle"] == "stonesignaldocs"[:15]
    plan = development_plan("pinterest")
    modes = {task["key"]: task["mode"] for task in plan}
    assert modes["human_verification"] == "human" and modes["boards"] == "guided"
    assert development_plan("youtube")[2]["mode"] in {"human", "api", "guided"}


def test_llm_profile_is_validated_and_clipped(monkeypatch):
    cfg = Settings(__import__("pathlib").Path("/tmp"), owner=OWNER,
                   llm_provider="openai-compatible", llm_api_key="test-key")
    monkeypatch.setattr(provisioning, "chat_json", Mock(return_value={
        "pillars": ["lost cities"], "keywords": ["derinkuyu"],
        "bio_en": "x" * 500, "bio_ar": "نبذة", "description": "desc",
        "captions": ["A stone door sealed a city."]}))
    profile = generate_profile(settings(), cfg)
    assert profile["source"] == "llm" and profile["pillars"] == ["lost cities"]
    assert len(profile["platforms"]["tiktok"]["bio_en"]) <= 80
    assert profile["caption_seeds"] == ["A stone door sealed a city."]
    monkeypatch.setattr(provisioning, "chat_json",
                        Mock(side_effect=provisioning.LLMError("down")))
    fallback = generate_profile(settings(), cfg)
    assert fallback["source"] == "deterministic" and fallback["llm_error"] == "LLMError"


def test_calendar_uses_schedule_and_timezone(store):
    cfg = settings()
    profile = generate_profile(cfg)
    rows = generate_calendar(cfg, profile, start=date(2026, 12, 14))  # Monday
    assert len(rows) == 30
    friday = next(row for row in rows if row["date"] == "2026-12-18")
    assert friday["platform"] == "youtube" and "T17:00" in friday["scheduled_at"]
    assert friday["timezone"] == "Africa/Tunis"
    assert all(row["caption_ar"] and row["hashtags"] for row in rows)
    store.save_settings(cfg, owner=OWNER)
    result = store.generate(cfg, start=date(2026, 12, 14))
    assert len(result["calendar"]) == 30
    assert len(store.board(cfg)["calendar"]) == 30
    assert store.get("instagram")["generated"]["handle"]


@pytest.fixture
def client(tmp_path):
    cfg = Settings(tmp_path, owner=OWNER)
    app = web.create_app(cfg, secret="test-secret")
    app.testing = True
    return app.test_client(), cfg


def sign_in(client):
    with client.session_transaction(base_url=BASE) as session:
        session["owner"] = OWNER
        session["csrf"] = "localtest"


def test_dashboard_and_api_require_auth_and_work(client):
    c, cfg = client
    assert c.get("/provisioning", base_url=BASE).location == "/"
    assert c.get("/api/v1/provisioning", base_url=BASE).location == "/"
    sign_in(c)
    page = c.get("/provisioning", base_url=BASE)
    assert page.status_code == 200 and b"Provisioning board" in page.data
    assert b"Gmail alone cannot" in page.data
    saved = c.put("/api/v1/platform-settings", base_url=BASE, json={"settings": settings()})
    assert saved.status_code == 200
    assert saved.json["settings"]["brand_name"] == "STONE & SIGNAL"
    rejected = c.put("/api/v1/platform-settings", base_url=BASE,
                     json={"settings": {**settings(), "password": "hunter2"}})
    assert rejected.status_code == 400 and "hunter2" not in rejected.get_data(as_text=True)
    generated = c.post("/api/v1/provisioning/generate", base_url=BASE, json={})
    assert generated.status_code == 200 and len(generated.json["calendar"]) == 30
    board = c.get("/api/v1/provisioning", base_url=BASE).json
    assert {p["platform"] for p in board["platforms"]} == set(PLATFORMS)
    action = c.post("/api/v1/provisioning/instagram/action", base_url=BASE, json={
        "action": "mark_existing", "handle": "stoneandsignaldocs",
        "profile_url": "https://www.instagram.com/stoneandsignaldocs/"})
    assert action.status_code == 200
    assert action.json["platform"]["existing_account"] == 1
    illegal = c.post("/api/v1/provisioning/x/action", base_url=BASE,
                     json={"action": "transition", "status": "ready"})
    assert illegal.status_code == 400
    # Dashboard form posts still require CSRF.
    assert c.post("/provisioning/generate", base_url=BASE, data={}).status_code == 403
    ok = c.post("/provisioning/generate", base_url=BASE, data={"csrf": "localtest"})
    assert ok.status_code == 302
