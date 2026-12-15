"""Registry completeness and the 28-platform expansion."""
import json
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from pathlib import Path

import pytest

from social_pilot import provisioning, web
from social_pilot.config import Settings
from social_pilot.provisioning import (
    CAPABILITIES,
    PLATFORM_GROUPS,
    PLATFORMS,
    ProvisioningError,
    ProvisioningStore,
    deterministic_profile,
    development_plan,
    platform_group,
    valid_handle,
    validate_settings,
)
from social_pilot.provisioning_runner import (
    PLATFORM_CHECKPOINTS,
    SENDER_DOMAINS,
    ProvisioningRunner,
    build_steps,
    fetch_verification_code,
    profile_url_for,
    validate_registry,
)
from social_pilot.queue import Queue

OWNER = "creator@example.com"
BASE = "http://127.0.0.1:7860"
ROOT = Path(__file__).resolve().parent.parent
NEW_PLATFORMS = {
    "linkedin", "reddit", "snapchat", "telegram", "discord", "twitch", "kick",
    "rumble", "dailymotion", "vimeo", "medium", "substack", "patreon", "kofi",
    "tumblr", "soundcloud", "spotify_podcasters", "linktree", "google_business",
}


def settings(**overrides):
    data = {
        "gmail": OWNER, "brand_name": "STONE & SIGNAL", "brand_hint": "StoneSignalDocs",
        "niche": "ancient mysteries, lost cities", "languages": ["en", "ar"],
        "persona": {"name": "Kairo", "description": "archivist", "voice": "deep",
                    "catchphrase": "Every stone remembers."},
        "timezone": "Africa/Tunis",
    }
    data.update(overrides)
    return validate_settings(data, owner=OWNER)


@pytest.fixture
def store(tmp_path):
    q = Queue(tmp_path)
    provisioning_store = ProvisioningStore(q)
    cfg = settings()
    provisioning_store.save_settings(cfg, owner=OWNER)
    provisioning_store.generate(cfg)
    return provisioning_store, cfg


def test_registry_is_complete_and_grouped():
    assert validate_registry() == []
    assert len(PLATFORMS) == 28
    assert NEW_PLATFORMS <= set(PLATFORMS)
    # Original nine keep their order for backward compatibility.
    assert PLATFORMS[:9] == ("youtube", "facebook", "instagram", "threads", "tiktok",
                             "pinterest", "x", "mastodon", "bluesky")
    grouped = [m for members in PLATFORM_GROUPS.values() for m in members]
    assert sorted(grouped) == sorted(PLATFORMS)
    for platform in PLATFORMS:
        assert platform_group(platform) == CAPABILITIES[platform]["group"]
        assert CAPABILITIES[platform]["signup_url"].startswith("https://")
        assert CAPABILITIES[platform]["entity"]
        assert CAPABILITIES[platform]["monetization"]
        assert PLATFORM_CHECKPOINTS[platform]
        assert platform in SENDER_DOMAINS
        plan = development_plan(platform)
        assert plan[0]["key"] == "check_existing"
        assert any(task["mode"] == "human" for task in plan)


def test_entities_are_modelled_accurately():
    assert CAPABILITIES["linkedin"]["entity"] == "page"
    assert CAPABILITIES["telegram"]["entity"] == "channel"
    assert CAPABILITIES["discord"]["entity"] == "server"
    assert CAPABILITIES["substack"]["entity"] == "publication"
    assert CAPABILITIES["spotify_podcasters"]["entity"] == "podcast_show"
    assert CAPABILITIES["google_business"]["entity"] == "business_profile"
    # ID-based URLs are recorded manually, never fabricated from a handle.
    assert profile_url_for("discord", "stonesignal") == ""
    assert profile_url_for("spotify_podcasters", "stonesignal") == ""
    assert profile_url_for("google_business", "stonesignal") == ""
    assert profile_url_for("telegram", "stonesignal") == "https://t.me/stonesignal"
    assert profile_url_for("substack", "stonesignal") == "https://stonesignal.substack.com/"


def test_every_platform_documented_en_and_ar():
    en = (ROOT / "docs/PLATFORM_PROVISIONING.md").read_text(encoding="utf-8")
    ar = (ROOT / "docs/PLATFORM_PROVISIONING.ar.md").read_text(encoding="utf-8")
    for platform in PLATFORMS:
        assert f"`{platform}`" in en, platform
        assert f"`{platform}`" in ar, platform
        assert CAPABILITIES[platform]["signup_url"] in en


def test_generated_profile_covers_all_platforms_within_limits():
    profile = deterministic_profile(settings())
    assert set(profile["platforms"]) == set(PLATFORMS)
    for platform, kit in profile["platforms"].items():
        assert valid_handle(platform, kit["handle"]), (platform, kit["handle"])
        assert len(kit["bio_en"]) <= provisioning.BIO_LIMITS[platform]
        assert len(kit["bio_ar"]) <= provisioning.BIO_LIMITS[platform]
        assert len(kit["display_name"]) <= provisioning.DISPLAY_LIMITS[platform]
        assert kit["entity"] == CAPABILITIES[platform]["entity"]
        assert kit["group"] == CAPABILITIES[platform]["group"]


def test_runner_steps_for_every_platform(store):
    provisioning_store, cfg = store
    for platform in PLATFORMS:
        steps = build_steps(platform, cfg, provisioning_store.get(platform)["generated"])
        kinds = [step["kind"] for step in steps]
        assert kinds[:3] == ["check_existing", "open_signup", "prefill"]
        assert kinds[-2:] == ["verify_profile", "profile_setup"]
        assert kinds.count("checkpoint") == len(PLATFORM_CHECKPOINTS[platform])


def test_bulk_start_and_summary(store):
    provisioning_store, cfg = store
    runner = ProvisioningRunner(provisioning_store.q, provisioning_store)
    result = runner.bulk_start(cfg)
    assert len(result["started"]) == len(PLATFORMS)
    assert result["errors"] == {} and result["skipped_ready"] == []
    summary = provisioning_store.summary()
    assert summary["total"] == 28
    assert summary["by_status"]["checking_existing"] == 28
    assert summary["by_group"]["video"]["total"] == 5
    # Idempotent: starting again resumes the same runs.
    again = runner.bulk_start(cfg)
    assert {row["run_id"] for row in again["started"]} == \
        {row["run_id"] for row in result["started"]}


def test_summary_shows_retry_schedule(store):
    provisioning_store, _ = store
    provisioning_store.transition("twitch", "checking_existing")
    provisioning_store.transition("twitch", "blocked", blocker_code="soft_block",
                                  blocker_detail="try later")
    summary = provisioning_store.summary()
    assert summary["blocked"] == 1
    assert summary["next_retries"][0]["platform"] == "twitch"
    assert summary["next_retries"][0]["next_retry_at"]


def test_export_import_roundtrip_without_secrets(store, tmp_path):
    provisioning_store, _ = store
    provisioning_store.mark_existing("telegram", "stonesignaldocs", "https://t.me/stonesignaldocs")
    provisioning_store.set_task("telegram", "channel_create", True)
    exported = provisioning_store.export_state(OWNER)
    text = json.dumps(exported)
    assert "password" not in text.casefold() and "secret_ref" in text  # env name only
    assert len(exported["accounts"]) == 28

    fresh = ProvisioningStore(Queue(tmp_path / "fresh"))
    result = fresh.import_state(json.loads(text), owner=OWNER)
    assert result["imported"] == 28
    account = fresh.get("telegram")
    assert account["handle"] == "stonesignaldocs" and account["existing_account"] == 1
    assert any(t["task_key"] == "channel_create" and t["status"] == "done"
               for t in account["tasks"])

    poisoned = json.loads(text)
    poisoned["accounts"][0]["password"] = "hunter2"
    with pytest.raises(ProvisioningError):
        fresh.import_state(poisoned, owner=OWNER)
    with pytest.raises(ProvisioningError):
        fresh.import_state({"version": 2}, owner=OWNER)


class FakeMailbox:
    def __init__(self, messages):
        self.messages = messages

    def search_messages(self, query, limit=20):
        self.query = query
        return {"messages": [{"id": str(i), "from": m["from"]}
                             for i, m in enumerate(self.messages)]}

    def message_summary(self, message_id):
        return self.messages[int(message_id)]


def test_gmail_code_new_platforms_and_phone_only_platforms():
    now = datetime.now(timezone.utc)
    box = FakeMailbox([{
        "from": "Twitch <no-reply@twitch.tv>", "subject": "Your verification code is 654321",
        "body_text": "code 654321", "date": format_datetime(now - timedelta(minutes=1)),
    }])
    found = fetch_verification_code(box, "twitch", operator_confirmed=True, now=now)
    assert found.code == "654321" and "twitch.tv" in box.query
    # Telegram codes arrive by phone/app, never email.
    with pytest.raises(ProvisioningError):
        fetch_verification_code(box, "telegram", operator_confirmed=True, now=now)


@pytest.fixture
def client(tmp_path):
    cfg = Settings(tmp_path, owner=OWNER)
    app = web.create_app(cfg, secret="test-secret")
    app.testing = True
    return app.test_client()


def login(client):
    with client.session_transaction(base_url=BASE) as session:
        session["owner"] = OWNER
        session["csrf"] = "localtest"


def test_dashboard_filter_group_bulk_export_import(client):
    login(client)
    assert client.put("/api/v1/platform-settings", base_url=BASE,
                      json={"settings": settings()}).status_code == 200
    client.post("/api/v1/provisioning/generate", base_url=BASE, json={})

    page = client.get("/provisioning?group=live", base_url=BASE)
    assert b"Twitch" in page.data and b"Kick" in page.data
    assert b"Status summary" in page.data
    search = client.get("/provisioning?q=telegram", base_url=BASE)
    assert b"Telegram Channel" in search.data

    bulk = client.post("/api/v1/provisioning/bulk-start", base_url=BASE, json={})
    assert bulk.status_code == 200 and len(bulk.json["started"]) == 28

    board = client.get("/api/v1/provisioning", base_url=BASE)
    assert board.json["registry_problems"] == []
    assert board.json["summary"]["total"] == 28
    assert set(board.json["groups"]) == set(PLATFORM_GROUPS)

    exported = client.get("/api/v1/provisioning/export", base_url=BASE)
    assert exported.status_code == 200 and len(exported.json["accounts"]) == 28
    imported = client.post("/api/v1/provisioning/import", base_url=BASE,
                           json=exported.json)
    assert imported.status_code == 200 and imported.json["imported"] == 28

    download = client.get("/provisioning/export.json", base_url=BASE)
    assert download.status_code == 200
    assert json.loads(download.data)["version"] == 1
