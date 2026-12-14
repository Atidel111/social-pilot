from dataclasses import replace
from unittest.mock import MagicMock, Mock
from urllib.parse import parse_qs, urlsplit

import pytest
from filelock import FileLock

from social_pilot import web
from social_pilot.config import Settings
from social_pilot.onboarding import load_niche
from social_pilot.queue import Queue
from social_pilot.setup_guide import checklist

BASE = "http://127.0.0.1:7860"
OWNER = "creator@example.com"
CHANNEL = "UC" + "a" * 22
PREVIEW = "f" * 64
PROFILE = {"niche": "programming-basics", "audience": "طلاب بايثون", "interests": "Python", "language": "both",
           "style": "educational", "hours": "5", "name": "Private Name", "location": "Tunis",
           "birthdate": "2000-12-12", "brand": "Studio North"}


@pytest.fixture
def cfg(tmp_path):
    return Settings(tmp_path, owner=OWNER, youtube_setup=True, youtube=CHANNEL)


@pytest.fixture
def app(cfg, monkeypatch):
    app = web.create_app(cfg, secret="test-secret")
    app.testing = True

    class SyncThread:
        def __init__(self, *, target, args, **kwargs):
            self.target, self.args = target, args

        def start(self):
            self.target(*self.args)

    monkeypatch.setattr(web, "Thread", SyncThread)
    return app


def get(client, path):
    return client.get(path, base_url=BASE)


def post(client, path, data=None, **headers):
    data = data or {}
    with client.session_transaction(base_url=BASE) as session:
        data.setdefault("csrf", session.get("csrf", ""))
    return client.post(path, data=data, base_url=BASE, headers=headers)


def sign_in(client):
    with client.session_transaction(base_url=BASE) as session:
        session["owner"] = OWNER
        session["csrf"] = "localtest"


def fake_preview():
    return {"state": "preview", "channel_id": CHANNEL, "current_name": "Demo Channel", "pin_required": False,
            "changes": {"description": {"current": "Original", "proposed": "New description"},
                        "keywords": {"current": "old", "proposed": "python"}},
            "preview_id": PREVIEW}


def test_auth_and_origin_guards(app):
    c = app.test_client()
    assert c.get(BASE.replace("127.0.0.1", "evil.example")).status_code == 400
    assert c.get(BASE.replace("7860", "8855")).status_code == 400
    assert get(c, "/dashboard").location == "/"
    assert get(c, "/downloads/kit").location == "/"
    response = get(c, "/")
    assert response.headers["Cache-Control"] == "no-store"
    assert response.headers["X-Frame-Options"] == "DENY"
    assert b"Sign in with Google" in response.data
    assert post(c, "/language", {"csrf": "bogus"}).status_code == 403
    assert post(c, "/language", {"lang": "ar"}, Origin="https://evil.example").status_code == 403
    assert post(c, "/language", {"lang": "ar"}).status_code == 302
    assert b'lang="ar" dir="rtl"' in get(c, "/").data


def test_google_sign_in_pins_state_verifier_and_owner(app, cfg, monkeypatch):
    c = app.test_client()
    get(c, "/")
    flow = Mock(code_verifier="verifier")
    flow.authorization_url.return_value = ("https://accounts.google.com/o/oauth2/v2/auth", "oauth-state")
    mocked_flow = Mock(return_value=flow)
    save = Mock()
    monkeypatch.setattr(web, "auth_flow", mocked_flow)
    monkeypatch.setattr(web, "save_authorization", save)
    assert post(c, "/connect").location.startswith("https://accounts.google.com/")
    flow.authorization_url.assert_called_once_with(
        prompt="consent select_account", login_hint=OWNER, access_type="offline", include_granted_scopes="true",
    )
    assert get(c, "/google/callback?state=wrong&code=test").location == "/"
    flow.fetch_token.assert_not_called()
    assert get(c, "/google/callback?state=oauth-state&code=test").location == "/"  # one-time state
    post(c, "/connect")
    assert get(c, "/google/callback?state=oauth-state&code=test").location == "/dashboard"
    mocked_flow.assert_called_with(cfg, BASE + "/google/callback", state="oauth-state", verifier="verifier")
    flow.fetch_token.assert_called_once_with(code="test", timeout=25)
    save.assert_called_once_with(cfg, flow.credentials)
    assert get(c, "/dashboard").status_code == 200
    assert post(c, "/logout").location == "/"
    assert get(c, "/settings").location == "/"


def test_mismatched_google_account_rejected(app, monkeypatch):
    c = app.test_client()
    get(c, "/")
    flow = Mock(code_verifier="verifier")
    flow.authorization_url.return_value = ("https://accounts.google.com/o/oauth2/v2/auth", "oauth-state")
    monkeypatch.setattr(web, "auth_flow", Mock(return_value=flow))
    monkeypatch.setattr(web, "save_authorization", Mock(side_effect=ValueError("Owner mismatch")))
    post(c, "/connect")
    assert get(c, "/google/callback?state=oauth-state&code=test").location == "/"
    assert get(c, "/dashboard").location == "/"


def test_gmail_api_requires_owner_session_and_returns_read_only_data(app, monkeypatch):
    c = app.test_client()
    assert get(c, "/api/v1/gmail/status").location == "/"
    sign_in(c)
    source = MagicMock()
    source.__enter__.return_value = source
    source.profile.return_value = {"email": OWNER, "messages_total": 5, "threads_total": 3}
    source.labels.return_value = [{"id": "INBOX", "name": "Inbox"}]
    source.search_messages.return_value = {
        "messages": [{"id": "abc123", "subject": "Test", "from": "a@example.com", "date": "Today",
                      "snippet": "<img src=x>", "labels": ["INBOX"], "attachments": []}],
        "next_page_token": "next-page", "result_size_estimate": 1,
    }
    source.message_summary.return_value = {"id": "abc123", "body_text": "<script>unsafe</script>"}
    monkeypatch.setattr(web, "GmailSource", Mock(return_value=source))

    status = get(c, "/api/v1/gmail/status")
    assert status.status_code == 200
    assert status.json["connected"] and status.json["api_read_only"]
    assert status.json["email"] == OWNER
    assert "token" not in status.get_data(as_text=True).lower()
    assert get(c, "/api/v1/gmail/labels").json["labels"][0]["id"] == "INBOX"
    messages = get(c, "/api/v1/gmail/messages?q=in%3Ainbox&limit=7&page_token=page")
    assert messages.status_code == 200 and messages.json["result_size_estimate"] == 1
    source.search_messages.assert_called_with("in:inbox", limit=7, page_token="page")
    assert get(c, "/api/v1/gmail/messages/bad!").status_code == 400
    assert get(c, "/api/v1/gmail/messages/abc123").json["body_text"] == "<script>unsafe</script>"
    page = get(c, "/gmail?q=in%3Ainbox&page_token=next-page")
    assert page.status_code == 200 and b"&lt;img src=x&gt;" in page.data and b"<img src=x>" not in page.data
    source.search_messages.assert_called_with("in:inbox", limit=25, page_token="next-page")


def test_google_route_uses_pkce_and_canonical_origin(app, cfg):
    (cfg.home / "web-credentials.json").write_text('{"web":{"client_id":"demo.apps.googleusercontent.com",'
                                                  '"client_secret":"dummy","auth_uri":"https://wrong.example",'
                                                  '"token_uri":"https://wrong.example"}}', encoding="utf-8")
    c = app.test_client()
    assert b"Continue with Google" in get(c, "/").data
    address = urlsplit(post(c, "/connect").location)
    data = parse_qs(address.query)
    assert address.netloc == "accounts.google.com"
    assert data["redirect_uri"] == [BASE + "/google/callback"]
    assert data["code_challenge_method"] == ["S256"] and data["code_challenge"]
    assert web.requested_scopes(cfg) == data["scope"][0].split()


def test_settings_start_preview_and_receipts(app, cfg, monkeypatch):
    c = app.test_client()
    sign_in(c)
    q = Queue(cfg.home)
    assert post(c, "/start").location == "/settings"
    q.record("sample", "accepted", "1 job(s)", jobs=[{"platform": "youtube", "title": "<script>unsafe</script>"}])
    assert post(c, "/settings", PROFILE | {"birthdate": "2000-02-31"}).status_code == 200
    assert q.get_profile("web_inputs") is None
    assert post(c, "/settings", PROFILE.copy()).location == "/dashboard"
    assert q.get_profile("web_inputs") and "Private Name" in q.get_profile("web_inputs")
    assert post(c, "/steps/youtube/1", {"done": "1"}).status_code == 302
    assert next(x for x in checklist(q) if x["platform"] == "youtube" and x["step_index"] == 1)["done"]
    assets = Mock(return_value={"provider": "none"})
    monkeypatch.setattr(web, "generate_assets", assets)
    yt = Mock(return_value=fake_preview())
    monkeypatch.setattr(web, "setup", yt)
    assert post(c, "/start").location == "/dashboard"
    assert load_niche(q).audience_ar == PROFILE["audience"]
    assert post(c, "/youtube/approve", {"preview": PREVIEW}).status_code == 400  # preview not displayed
    body = get(c, "/dashboard").data
    assert b"New description" in body and b"Approve and apply this preview" in body
    assert b"&lt;script&gt;unsafe&lt;/script&gt;" in body and b"1 job(s)" in body
    assert b"Private Name" not in body and b"2000-12-12" not in body
    kit = get(c, "/downloads/kit")
    assert kit.status_code == 200 and b"Studio North" in kit.data
    assert PROFILE["audience"].encode() in kit.data
    assert b"Private Name" not in kit.data and b"2000-12-12" not in kit.data
    assets.assert_called_once_with(cfg)
    assert yt.call_count == 1 and not yt.call_args.kwargs
    assert post(c, "/youtube/approve", {"preview": "e" * 64}).status_code == 400
    get(c, "/dashboard")
    yt.return_value = {"state": "applied"}
    assert post(c, "/youtube/approve", {"preview": PREVIEW}).location == "/dashboard"
    assert yt.call_args.args[1].youtube_approved_preview_id == PREVIEW
    assert yt.call_args.kwargs == {"unattended": True}
    assert post(c, "/youtube/approve", {"preview": PREVIEW}).status_code == 400


def test_start_uses_only_env_preapproved_id_and_respects_uncertain_write(cfg, monkeypatch):
    cfg = replace(cfg, zero_touch=True, youtube_approved_preview_id=PREVIEW)
    app = web.create_app(cfg, secret="test-secret")
    c = app.test_client()
    sign_in(c)
    monkeypatch.setattr(web, "generate_assets", Mock(return_value={"provider": "none"}))
    yt = Mock(return_value={"state": "applied"})
    monkeypatch.setattr(web, "setup", yt)
    assert post(c, "/settings", PROFILE.copy()).location == "/dashboard"
    q = Queue(cfg.home)
    web.write_json(q, f"youtube_setup:{OWNER}:write", {"state": "review_required"})
    assert post(c, "/start").status_code == 302
    wait_for_setup(q)
    yt.assert_not_called()
    web.write_json(q, f"youtube_setup:{OWNER}:write", {"state": "applied"})
    assert post(c, "/start").status_code == 302
    wait_for_setup(q)
    assert yt.call_count == 1 and yt.call_args.args[1] == cfg
    assert yt.call_args.kwargs == {"unattended": True}


def wait_for_setup(q):
    with FileLock(q.path.parent / "setup.lock", timeout=3):
        assert web.read_json(q, "web_run", {})["state"] == "ready"


def test_setup_lock_keeps_status_responsive(app, cfg):
    c = app.test_client()
    sign_in(c)
    q = Queue(cfg.home)
    with FileLock(cfg.home / "setup.lock", timeout=0):
        web.write_json(q, "web_run", {"state": "artwork"})
        assert post(c, "/start").location == "/dashboard"
        assert b'http-equiv="refresh"' in get(c, "/dashboard").data
    assert b"Setup stopped before it finished" in get(c, "/dashboard").data


def test_unified_api_is_owner_session_bound(app, cfg):
    c = app.test_client()
    assert get(c, "/api/v1/status").location == "/"

    sign_in(c)
    q = Queue(cfg.home)
    q.record("api-test", "accepted", "1 job(s)", jobs=[{
        "platform": "youtube",
        "title": "API title",
        "caption": "API caption",
    }])

    status = get(c, "/api/v1/status")
    assert status.status_code == 200
    assert status.get_json()["targets"]["youtube"] == CHANNEL
    assert status.get_json()["queue"]["counts"]

    jobs = get(c, "/api/v1/jobs")
    assert jobs.status_code == 200
    assert jobs.get_json()["jobs"][0]["title"] == "API title"

    platforms = get(c, "/api/v1/platforms")
    assert platforms.status_code == 200
    assert {item["name"] for item in platforms.get_json()["platforms"]} == {
        "youtube", "facebook", "tiktok", "mastodon", "bluesky",
    }

    invalid = c.post("/api/v1/validate", json={"jobs": [{"platform": "unknown"}]}, base_url=BASE)
    assert invalid.status_code in {400, 200}
    assert invalid.get_json()["valid"] is False or "problems" in invalid.get_json()

    result = c.post("/api/v1/jobs/1/dismiss", base_url=BASE)
    assert result.status_code == 409


def test_mastodon_platform_api_never_exposes_access_token(cfg):
    configured = replace(
        cfg,
        mastodon_instance="https://mastodon.example",
        mastodon_access_token="private-token-value",
        mastodon_account_id="123456789012345",
        bluesky_identifier="creator.bsky.social",
        bluesky_app_password="private-app-password",
        bluesky_did="did:plc:abcdefghijklmnopqrstuvwx",
    )
    app = web.create_app(configured, secret="test-secret")
    client = app.test_client()
    sign_in(client)

    response = get(client, "/api/v1/platforms")
    assert response.status_code == 200
    mastodon = next(item for item in response.get_json()["platforms"] if item["name"] == "mastodon")
    assert mastodon == {"name": "mastodon", "configured": True, "target": "123456789012345"}
    assert b"private-token-value" not in response.data
    bluesky = next(item for item in response.get_json()["platforms"] if item["name"] == "bluesky")
    assert bluesky == {"name": "bluesky", "configured": True, "target": "did:plc:abcdefghijklmnopqrstuvwx"}
    assert b"private-app-password" not in response.data

    invalid = client.post(
        "/api/v1/validate",
        json={"jobs": [{"platform": "mastodon", "video": "/missing.mp4", "caption": "post"}]},
        base_url=BASE,
    )
    assert invalid.status_code == 200
    assert invalid.get_json()["valid"] is False
    unsupported_schedule = client.post(
        "/api/v1/validate",
        json={"jobs": [{
            "platform": "bluesky", "video": "/missing.mp4", "caption": "post",
            "schedule_at": "2030-01-01T10:00:00+00:00",
        }]},
        base_url=BASE,
    )
    assert unsupported_schedule.status_code == 200
    assert any("scheduled publishing is not supported" in problem
               for problem in unsupported_schedule.get_json()["problems"])


def test_dashboard_registers_and_removes_accounts(app, cfg):
    client = app.test_client()
    sign_in(client)
    added = post(client, "/accounts", {
        "platform": "youtube",
        "label": "قناتي الثانية",
        "target": "UC" + "b" * 22,
    })
    assert added.status_code == 302
    accounts = get(client, "/api/v1/accounts").get_json()["accounts"]
    assert len(accounts) == 1
    account = accounts[0]
    assert account["platform"] == "youtube"
    assert account["target"] == "UC" + "b" * 22
    assert "قناتي الثانية".encode() in get(client, "/dashboard").data

    duplicate = post(client, "/accounts", {
        "platform": "youtube",
        "label": "duplicate",
        "target": account["target"],
    })
    assert duplicate.status_code == 302
    assert len(get(client, "/api/v1/accounts").get_json()["accounts"]) == 1

    removed = post(client, f"/accounts/{account['account_id']}/remove")
    assert removed.status_code == 302
    assert get(client, "/api/v1/accounts").get_json()["accounts"] == []


def test_dashboard_rejects_malformed_account_targets(app):
    client = app.test_client()
    sign_in(client)
    response = post(client, "/accounts", {"platform": "youtube", "label": "bad", "target": "not-a-channel"})
    assert response.status_code == 302
    assert get(client, "/api/v1/accounts").get_json()["accounts"] == []


def test_intelligence_api_records_bounded_analysis(app):
    client = app.test_client()
    sign_in(client)
    response = client.post(
        "/api/v1/intelligence/analyze",
        json={"body": "Upload processing; please wait", "title": "Studio",
              "url": "https://example.test/upload", "controls": [{"text": "Publish", "disabled": False}]},
        base_url=BASE,
    )
    assert response.status_code == 200
    analysis = response.get_json()
    assert analysis["state"] == "processing"
    assert analysis["source"] == "heuristic"

    history = get(client, "/api/v1/intelligence/history")
    assert history.status_code == 200
    assert history.get_json()["events"][0]["state"] == "processing"


def test_intelligence_button_ranking_endpoint(app):
    client = app.test_client()
    sign_in(client)
    response = client.post(
        "/api/v1/intelligence/buttons",
        json={
            "labels": ["Next", "Continue"],
            "forbidden": ["Cancel", "Delete"],
            "controls": [
                {"tag": "button", "role": "button", "text": "Cancel", "disabled": False},
                {"tag": "button", "role": "button", "text": "Next", "disabled": False},
            ],
        },
        base_url=BASE,
    )
    assert response.status_code == 200
    ranked = response.get_json()["ranked"]
    assert ranked
    assert ranked[0]["text"] == "Next"


def test_owner_cannot_be_changed_in_place(cfg):
    web.create_app(cfg)
    with pytest.raises(ValueError, match="different dashboard owner"):
        web.create_app(replace(cfg, owner="other@example.com"))
