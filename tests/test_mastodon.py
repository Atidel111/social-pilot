from unittest.mock import Mock
from urllib.error import HTTPError

import pytest

from social_pilot.config import Settings
from social_pilot.mastodon import MastodonAPIError, MastodonPublisher, validate_job

ACCOUNT_ID = "123456789012345"


@pytest.fixture
def cfg(tmp_path):
    return Settings(
        tmp_path,
        mastodon_instance="https://mastodon.example",
        mastodon_access_token="secret-token",
        mastodon_account_id=ACCOUNT_ID,
    )


def test_validate_job_rejects_missing_and_oversized_media(tmp_path):
    assert validate_job({"video": tmp_path / "missing.mp4", "caption": "post"})
    video = tmp_path / "large.mp4"
    video.write_bytes(b"x" * (20 * 1024 * 1024 + 1))
    assert "20 MiB" in " ".join(validate_job({"video": video, "caption": "post"}))
    assert validate_job({"video": video, "caption": "post", "options": {"visibility": "public"}})


def test_ready_requires_exact_pinned_account(cfg):
    publisher = MastodonPublisher(cfg)
    publisher._request = Mock(return_value={"id": ACCOUNT_ID})
    assert publisher._ready(ACCOUNT_ID)
    assert not publisher._ready("999")


def test_post_uploads_media_then_publishes(cfg, tmp_path):
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"video")
    job = {"platform": "mastodon", "video": str(video), "caption": "مرحبا"}
    publisher = MastodonPublisher(cfg)
    publisher._request = Mock(side_effect=[
        {"id": "42", "url": None},
        {"id": "42", "url": "https://cdn.example/video.mp4"},
        {"id": "99", "url": "https://mastodon.example/@owner/99"},
    ])
    result = publisher._post(job)

    assert result == {
        "ok": True, "status": "published", "post_id": "99",
        "url": "https://mastodon.example/@owner/99",
    }
    calls = publisher._request.call_args_list
    assert calls[0].args[:2] == ("POST", "/api/v2/media")
    assert b'name="file"; filename="clip.mp4"' in calls[0].args[2]
    assert calls[1].args[:2] == ("GET", "/api/v1/media/42")
    assert calls[2].args[:2] == ("POST", "/api/v1/statuses")
    assert b"status=%D9%85%D8%B1%D8%AD%D8%A8%D8%A7" in calls[2].args[2]


def test_scheduled_post_uses_api_schedule_field(cfg, tmp_path):
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"video")
    job = {"platform": "mastodon", "video": str(video), "caption": "scheduled",
           "schedule_at": "2030-01-01T10:00:00+00:00"}
    publisher = MastodonPublisher(cfg)
    publisher._request = Mock(side_effect=[
        {"id": "42", "url": "https://cdn.example/video.mp4"},
        {"id": "99", "scheduled_at": job["schedule_at"]},
    ])

    result = publisher._post(job)
    assert result["status"] == "scheduled"
    assert b"scheduled_at=2030-01-01T10%3A00%3A00%2B00%3A00" in publisher._request.call_args.args[2]


def test_api_errors_do_not_include_response_body_or_token(cfg):
    publisher = MastodonPublisher(cfg)
    error = HTTPError("https://mastodon.example/api", 401, "unauthorized", {}, None)
    publisher._opener.open = Mock(side_effect=error)
    with pytest.raises(MastodonAPIError, match="HTTP 401") as raised:
        publisher._request("GET", "/api/v1/accounts/verify_credentials")
    assert "secret-token" not in str(raised.value)
