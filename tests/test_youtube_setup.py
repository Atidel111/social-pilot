import json
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

import httplib2
import pytest
from googleapiclient.errors import HttpError

from social_pilot.config import Settings
from social_pilot.gmail_client import YOUTUBE_SCOPE, authorize, scopes
from social_pilot.queue import Queue
from social_pilot.youtube_setup import (
    Draft,
    SetupError,
    load_draft,
    make_keywords,
    run_setup,
    setup,
    setup_status,
    youtube_api,
)

A, B = "UC" + "a" * 22, "UC" + "b" * 22
DRAFT = Draft("Arabic tech", "arabictech", "تقنية بالعربية\nTech in Arabic", 'تقنية "AI tools"')


def channel(identifier=A, **overrides):
    return {
        "id": identifier,
        "etag": "v1",
        "snippet": {"title": "Existing title"},
        "brandingSettings": {
            "channel": {"title": "Existing title", "description": "Old", "keywords": "old",
                        "country": "TN", "defaultLanguage": "ar", **overrides},
            "image": {"bannerExternalUrl": "https://example.test/banner"},
        },
    }


def mock_api(*pages):
    api = Mock()
    api.channels.return_value.list.return_value.execute.side_effect = pages
    return api


@pytest.fixture
def local(tmp_path):
    cfg = Settings(tmp_path, owner="creator@example.test", youtube_setup=True, youtube=A)
    return Queue(tmp_path), cfg


def test_default_does_not_request_youtube_or_touch_api(tmp_path):
    cfg = Settings(tmp_path)
    assert YOUTUBE_SCOPE not in scopes(cfg)
    with pytest.raises(SetupError, match="Enable"):
        setup(Queue(tmp_path), cfg)


def test_scope_opt_in_and_no_write_when_grant_missing(tmp_path, monkeypatch):
    cfg = Settings(tmp_path, youtube_setup=True)
    flow_factory = Mock()
    flow = flow_factory.from_client_secrets_file.return_value
    flow.run_local_server.return_value.granted_scopes = scopes(cfg)
    monkeypatch.setattr("social_pilot.gmail_client.InstalledAppFlow", flow_factory)
    with pytest.raises(ValueError, match="did not grant"):
        authorize(cfg)
    assert flow_factory.from_client_secrets_file.call_args.args[1] == [*scopes(cfg), YOUTUBE_SCOPE]
    assert not (tmp_path / "gmail-token.json").exists()


def test_youtube_token_requires_scope_and_matching_gmail(local, monkeypatch):
    _, cfg = local
    token = cfg.home / "gmail-token.json"
    token.write_text(json.dumps({"scopes": scopes(cfg)}), encoding="utf-8")
    with pytest.raises(SetupError, match="missing"):
        youtube_api(cfg)
    token.write_text(json.dumps({"scopes": [*scopes(cfg), YOUTUBE_SCOPE]}), encoding="utf-8")
    creds = Mock()
    monkeypatch.setattr("social_pilot.youtube_setup.Credentials.from_authorized_user_info", Mock(return_value=creds))
    gmail = Mock(side_effect=ValueError("wrong account"))
    build = Mock()
    monkeypatch.setattr("social_pilot.youtube_setup.GmailSource", gmail)
    monkeypatch.setattr("social_pilot.youtube_setup.build", build)
    with pytest.raises(ValueError, match="wrong account"):
        youtube_api(cfg)
    gmail.assert_called_once_with(cfg, creds)
    build.assert_not_called()


def test_manual_creation_without_write(local):
    q, cfg = local
    api = mock_api({"items": []})
    out = run_setup(q, cfg, api, DRAFT)
    assert out["state"] == "manual_create"
    assert out["name"] == DRAFT.name and "support.google.com" in out["create_guide"]
    assert setup_status(q, cfg)["last_check"]["state"] == "manual_create"
    api.channels.return_value.update.assert_not_called()


@pytest.mark.parametrize("reason, state", [("youtubeSignupRequired", "manual_create"), ("quotaExceeded", None)])
def test_no_channel_error_is_not_conflated_with_quota(local, reason, state):
    q, cfg = local
    payload = json.dumps({"error": {"message": "Provider error", "errors": [{"reason": reason}]}}).encode()
    api = mock_api(HttpError(httplib2.Response({"status": "403"}), payload))
    if state:
        assert run_setup(q, cfg, api, DRAFT)["state"] == state
    else:
        with pytest.raises(HttpError):
            run_setup(q, cfg, api, DRAFT)
    api.channels.return_value.update.assert_not_called()


def test_multiple_channels_and_pagination(tmp_path):
    q = Queue(tmp_path)
    cfg = Settings(tmp_path, owner="creator@example.test")
    api = mock_api({"items": [channel()], "nextPageToken": "next"}, {"items": [channel(B)]})
    output = run_setup(q, cfg, api, DRAFT)
    assert output["state"] == "choose_channel"
    assert [item["id"] for item in output["channels"]] == [A, B]
    assert api.channels.return_value.list.call_args.kwargs["pageToken"] == "next"
    api.channels.return_value.update.assert_not_called()


def test_not_owned_pin(local):
    q, cfg = local
    api = mock_api({"items": [channel(B)]})
    assert run_setup(q, cfg, api, DRAFT)["state"] == "pinned_channel_not_found"
    api.channels.return_value.update.assert_not_called()


def test_must_pin_and_approve_matching_preview(local):
    q, cfg = local
    cfg = Settings(cfg.home, owner=cfg.owner)
    api = mock_api(*([{"items": [channel()]}] * 2))
    preview = run_setup(q, cfg, api, DRAFT)
    assert preview["pin_required"]
    with pytest.raises(SetupError, match="Set SOCIAL_PILOT_YOUTUBE_CHANNEL_ID"):
        run_setup(q, cfg, api, DRAFT, preview["preview_id"])
    api.channels.return_value.update.assert_not_called()


def test_stale_preview_rejected(local):
    q, cfg = local
    api = mock_api({"items": [channel()]}, {"items": [channel(country="FR")]})
    preview = run_setup(q, cfg, api, DRAFT)
    assert preview["changes"]["description"] == {"current": "Old", "proposed": DRAFT.description}
    with pytest.raises(SetupError, match="stale"):
        run_setup(q, cfg, api, DRAFT, preview["preview_id"])
    api.channels.return_value.update.assert_not_called()


def test_apply_updates_two_fields_and_preserves_branding(local):
    q, cfg = local
    before = channel(trackingAnalyticsAccountId="existing", unsubscribedTrailer="trailer")
    after = channel(description=DRAFT.description, keywords=DRAFT.keywords,
                    trackingAnalyticsAccountId="existing", unsubscribedTrailer="trailer")
    api = mock_api({"items": [before]}, {"items": [before]}, {"items": [after]}, {"items": [after]})
    preview = run_setup(q, cfg, api, DRAFT)
    result = run_setup(q, cfg, api, DRAFT, preview["preview_id"])
    assert result["state"] == "applied"
    assert result["channel_id"] == A
    updated = api.channels.return_value.update
    payload = updated.call_args.kwargs
    assert payload["part"] == "brandingSettings"
    assert payload["body"]["id"] == A
    fields = payload["body"]["brandingSettings"]
    assert fields["channel"] == {k: v for k, v in after["brandingSettings"]["channel"].items() if k != "title"}
    assert fields["image"] == before["brandingSettings"]["image"]
    updated.return_value.execute.assert_called_once_with(num_retries=0)
    assert setup_status(q, cfg)["last_write"]["state"] == "applied"
    assert run_setup(q, cfg, api, DRAFT)["state"] == "already_current"
    assert updated.call_count == 1
    assert setup_status(q, Settings(cfg.home, owner="different@example.test"))["last_write"] is None


def test_verification_failure_persists_review(local):
    q, cfg = local
    api = mock_api(*([{"items": [channel()]}] * 3))
    preview = run_setup(q, cfg, api, DRAFT)
    with pytest.raises(SetupError, match="did not confirm"):
        run_setup(q, cfg, api, DRAFT, preview["preview_id"])
    assert setup_status(q, cfg)["last_write"]["state"] == "review_required"
    api.channels.return_value.update.assert_called_once()


def test_unrecognized_branding_fails_closed(local):
    q, cfg = local
    api = mock_api({"items": [channel(newSetting=True)]})
    with pytest.raises(SetupError, match="Unexpected existing branding"):
        run_setup(q, cfg, api, DRAFT)
    api.channels.return_value.update.assert_not_called()


def test_kit_parsing_keyword_limit_and_quotes(local):
    _, cfg = local
    assert make_keywords(['شروحات', 'tools "for" school', 'شروحات', 'x' * 501]) == 'شروحات "tools for school"'
    with pytest.raises(SetupError, match="brand kit"):
        load_draft(cfg)
    folder = cfg.home / "brand"
    folder.mkdir()
    p = {"display_name": "الاسم", "handle": "creator", "description": "a" * 1001, "keywords": ["tech"]}
    (folder / "brand-kit.json").write_text(json.dumps({"platforms": {"youtube": p}}), encoding="utf-8")
    assert load_draft(cfg) == Draft("الاسم", "creator", "a" * 1000, "tech")


NEW_BANNER = "https://yt.example.test/banner-new"


def write_banner(home):
    from social_pilot.branding import render_placeholder_png
    folder = home / "brand" / "assets"
    folder.mkdir(parents=True)
    (folder / "banner.png").write_bytes(render_placeholder_png("AT", 64, 36))


def banner_api(api, url=NEW_BANNER):
    api.channelBanners.return_value.insert.return_value.execute.return_value = {"url": url}
    return api


def youtube_steps(q):
    from social_pilot.setup_guide import checklist
    return {row["step_index"]: bool(row["done"]) for row in checklist(q) if row["platform"] == "youtube"}


def test_preview_reports_missing_banner_and_apply_skips_it(local):
    q, cfg = local
    api = mock_api({"items": [channel()]}, {"items": [channel()]},
                   {"items": [channel(description=DRAFT.description, keywords=DRAFT.keywords)]})
    preview = run_setup(q, cfg, api, DRAFT)
    assert preview["banner"]["asset"] is None and "brandassets" in preview["banner"]["note"]
    result = run_setup(q, cfg, api, DRAFT, preview["preview_id"])
    assert result["state"] == "applied"
    assert setup_status(q, cfg)["last_write"]["steps"]["banner"] == "skipped_no_asset"
    api.channelBanners.return_value.insert.assert_not_called()
    steps = youtube_steps(q)
    assert steps[4] and not steps[5]


def test_apply_uploads_banner_and_ticks_checklist(local):
    q, cfg = local
    write_banner(cfg.home)
    after = channel(description=DRAFT.description, keywords=DRAFT.keywords)
    after["brandingSettings"]["image"] = {"bannerExternalUrl": NEW_BANNER}
    api = banner_api(mock_api({"items": [channel()]}, {"items": [channel()]}, {"items": [after]}))
    preview = run_setup(q, cfg, api, DRAFT)
    asset = preview["banner"]["asset"]
    assert asset["bytes"] > 0 and asset["sha256"] and preview["banner"]["current"].endswith("/banner")
    result = run_setup(q, cfg, api, DRAFT, preview["preview_id"])
    assert result["state"] == "applied"
    insert = api.channelBanners.return_value.insert
    insert.assert_called_once()
    assert insert.call_args.kwargs["media_body"].size() == asset["bytes"]
    fields = api.channels.return_value.update.call_args.kwargs["body"]["brandingSettings"]
    assert fields["image"]["bannerExternalUrl"] == NEW_BANNER
    assert fields["channel"]["description"] == DRAFT.description
    steps = setup_status(q, cfg)["last_write"]["steps"]
    assert steps == {"description": "applied", "keywords": "applied", "banner": "applied"}
    done = youtube_steps(q)
    assert done[4] and done[5]


def test_banner_upload_failure_marks_review(local):
    q, cfg = local
    write_banner(cfg.home)
    api = mock_api({"items": [channel()]}, {"items": [channel()]})
    api.channelBanners.return_value.insert.return_value.execute.side_effect = HttpError(
        httplib2.Response({"status": "403"}), b'{"error": {"message": "quota", "errors": []}}')
    preview = run_setup(q, cfg, api, DRAFT)
    with pytest.raises(SetupError, match="failed"):
        run_setup(q, cfg, api, DRAFT, preview["preview_id"])
    assert setup_status(q, cfg)["last_write"]["state"] == "review_required"
    api.channels.return_value.update.assert_not_called()
    assert not youtube_steps(q)[5]


def test_unconfirmed_banner_marks_review(local):
    q, cfg = local
    write_banner(cfg.home)
    after = channel(description=DRAFT.description, keywords=DRAFT.keywords)  # old banner URL kept
    api = banner_api(mock_api({"items": [channel()]}, {"items": [channel()]}, {"items": [after]}))
    preview = run_setup(q, cfg, api, DRAFT)
    with pytest.raises(SetupError, match="did not confirm"):
        run_setup(q, cfg, api, DRAFT, preview["preview_id"])
    assert setup_status(q, cfg)["last_write"]["state"] == "review_required"
    assert not youtube_steps(q)[5]


def approve_unattended(q, cfg, row=None):
    preview = run_setup(q, cfg, mock_api({"items": [row or channel()]}), DRAFT)
    return replace(cfg, zero_touch=True, youtube_approved_preview_id=preview["preview_id"])


def test_unattended_applies_exact_plan_once(local):
    q, cfg = local
    write_banner(cfg.home)
    cfg = approve_unattended(q, cfg)
    after = channel(description=DRAFT.description, keywords=DRAFT.keywords)
    after["brandingSettings"]["image"] = {"bannerExternalUrl": NEW_BANNER}
    api = banner_api(mock_api({"items": [channel()]}, {"items": [after]}))
    out = run_setup(q, cfg, api, DRAFT, unattended=True)
    assert out["state"] == "applied"
    assert out["studio_manual"]["name_and_handle"]["checklist_step"] == 2
    assert out["studio_manual"]["profile_picture"]["checklist_step"] == 7
    assert "Upload or Change" in out["studio_manual"]["profile_picture"]["en"]
    assert "تحميل" in out["studio_manual"]["profile_picture"]["ar"]
    assert not youtube_steps(q)[2] and not youtube_steps(q)[7]
    assert youtube_steps(q)[4] and youtube_steps(q)[5]
    assert run_setup(q, cfg, api, DRAFT, unattended=True)["state"] == "already_applied"
    api.channels.return_value.update.assert_called_once()
    api.channelBanners.return_value.insert.assert_called_once()


@pytest.mark.parametrize("option, value, error", [
    ("zero_touch", False, "ZERO_TOUCH"),
    ("owner", "", "Gmail owner"),
    ("youtube", "", "exact channel ID"),
    ("youtube_approved_preview_id", "x", "APPROVED_PREVIEW_ID"),
])
def test_unattended_preconditions(local, option, value, error):
    q, cfg = local
    cfg = replace(approve_unattended(q, cfg), **{option: value})
    api = mock_api()
    with pytest.raises(SetupError, match=error):
        run_setup(q, cfg, api, DRAFT, unattended=True)
    api.channels.assert_not_called()


@pytest.mark.parametrize("change", ["draft", "channel", "current", "banner", "owner"])
def test_unattended_rejects_stale_or_wrong_plan(local, change):
    q, cfg = local
    write_banner(cfg.home)
    cfg = approve_unattended(q, cfg)
    row, draft = channel(), DRAFT
    if change == "draft":
        draft = replace(DRAFT, description="Not approved")
    elif change == "channel":
        row = channel(B)
        cfg = replace(cfg, youtube=B)
    elif change == "current":
        row = channel(country="FR")
    elif change == "banner":
        (cfg.home / "brand" / "assets" / "banner.png").unlink()
    elif change == "owner":
        cfg = replace(cfg, owner="different@example.test")
    api = mock_api({"items": [row]})
    with pytest.raises(SetupError, match="preview is stale"):
        run_setup(q, cfg, api, draft, unattended=True)
    api.channels.return_value.update.assert_not_called()
    api.channelBanners.assert_not_called()


def test_flag_does_not_make_normal_preview_mutating(local):
    q, cfg = local
    cfg = approve_unattended(q, cfg)
    api = mock_api({"items": [channel()]})
    assert run_setup(q, cfg, api, DRAFT)["state"] == "preview"
    api.channels.return_value.update.assert_not_called()


def test_unattended_uncertain_attempt_not_retried(local):
    q, cfg = local
    cfg = approve_unattended(q, cfg)
    api = mock_api({"items": [channel()]}, {"items": [channel()]})
    with pytest.raises(SetupError, match="did not confirm"):
        run_setup(q, cfg, api, DRAFT, unattended=True)
    with pytest.raises(SetupError, match="uncertain attempt"):
        run_setup(q, cfg, api, DRAFT, unattended=True)
    api.channels.return_value.update.assert_called_once()
    assert setup_status(q, cfg)["last_write"]["state"] == "review_required"


def test_unattended_missing_channel_never_selects_another(local):
    q, cfg = local
    cfg = approve_unattended(q, cfg)
    api = mock_api({"items": [channel(B)]})
    with pytest.raises(SetupError, match="No exact channel"):
        run_setup(q, cfg, api, DRAFT, unattended=True)
    api.channels.return_value.update.assert_not_called()


def test_banner_modified_after_check_is_not_sent(local, monkeypatch):
    from social_pilot.branding import banner_asset, render_placeholder_png

    q, cfg = local
    write_banner(cfg.home)
    cfg = approve_unattended(q, cfg)

    def swap_after_read(settings):
        item = banner_asset(settings)
        Path(item["path"]).write_bytes(render_placeholder_png("ALT", 64, 36))
        return item

    monkeypatch.setattr("social_pilot.youtube_setup.banner_asset", swap_after_read)
    api = mock_api({"items": [channel()]})
    with pytest.raises(SetupError, match="local banner changed"):
        run_setup(q, cfg, api, DRAFT, unattended=True)
    api.channelBanners.assert_not_called()
    api.channels.return_value.update.assert_not_called()


def test_checklist_migration_preserves_verified_banner_without_ticking_avatar(local):
    q, _ = local
    with q.connect() as db:
        db.execute("INSERT INTO setup_steps VALUES ('youtube',5,'Old combined artwork','Old',1,CURRENT_TIMESTAMP)")
    assert youtube_steps(q)[5] and not youtube_steps(q)[7]
    with q.connect() as db:
        assert db.execute("SELECT title_en FROM setup_steps WHERE platform='youtube' AND step_index=5").fetchone()[0] == (
            "Publish the channel banner")


def test_cli_routes_unattended_only_when_explicit(tmp_path, monkeypatch, capsys):
    from social_pilot.cli import main

    monkeypatch.setenv("SOCIAL_PILOT_HOME", str(tmp_path))
    monkeypatch.setenv("SOCIAL_PILOT_ZERO_TOUCH", "1")
    monkeypatch.setenv("SOCIAL_PILOT_YOUTUBE_APPROVED_PREVIEW_ID", "a" * 64)
    fake = Mock(return_value={"state": "applied"})
    monkeypatch.setattr("social_pilot.cli.setup", fake)
    assert main(["youtube-setup", "--unattended"]) == 0
    assert json.loads(capsys.readouterr().out) == {"state": "applied"}
    assert fake.call_args.args[1].zero_touch
    assert fake.call_args.args[1].youtube_approved_preview_id == "a" * 64
    assert fake.call_args.kwargs == {"unattended": True}
    assert main(["youtube-setup"]) == 0
    assert fake.call_args.kwargs == {"unattended": False}
    main(["youtube-setup", "--status"])
    assert fake.call_count == 2
    with pytest.raises(SystemExit) as exc:
        main(["youtube-setup", "--apply", "b" * 64, "--unattended"])
    assert exc.value.code == 2
