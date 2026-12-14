import json
from unittest.mock import Mock
from urllib.error import HTTPError

import pytest

from social_pilot.bluesky import BlueskyAPIError, BlueskyPublisher, validate_job
from social_pilot.config import Settings

DID = "did:plc:abcdefghijklmnopqrstuvwx"


@pytest.fixture
def cfg(tmp_path):
    return Settings(
        tmp_path,
        bluesky_service_url="https://bsky.social",
        bluesky_identifier="creator.bsky.social",
        bluesky_app_password="app-password",
        bluesky_did=DID,
    )


def test_validate_job_rejects_unsupported_schedule_and_non_mp4(tmp_path):
    video = tmp_path / "clip.mov"
    video.write_bytes(b"video")
    assert any("MP4" in problem for problem in validate_job({
        "video": video, "caption": "post",
    }))
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"video")
    problems = validate_job({"video": video, "caption": "post", "schedule_at": "2030-01-01T10:00:00Z"})
    assert any("scheduled publishing is not supported" in problem for problem in problems)


def test_ready_requires_the_pinned_did(cfg):
    publisher = BlueskyPublisher(cfg)
    publisher._request = Mock(return_value={"did": DID, "handle": "creator.bsky.social", "accessJwt": "jwt"})
    assert publisher._ready(DID)
    assert publisher._access_jwt == "jwt"
    assert not publisher._ready("did:plc:anotherdid")


def test_post_uploads_video_waits_for_processing_and_creates_record(cfg, tmp_path):
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"video-bytes")
    publisher = BlueskyPublisher(cfg)
    blob = {"$type": "blob", "ref": {"$link": "bafy"}, "mimeType": "video/mp4", "size": len(b"video-bytes")}
    publisher._request = Mock(side_effect=[
        {"did": DID, "handle": "creator.bsky.social", "accessJwt": "jwt"},
        {"jobStatus": {"jobId": "job-1", "state": "JOB_STATE_CREATED"}},
        {"jobStatus": {"jobId": "job-1", "state": "JOB_STATE_COMPLETED", "blob": blob}},
        {"uri": f"at://{DID}/app.bsky.feed.post/record-key", "cid": "bafy"},
    ])
    result = publisher._post({
        "platform": "bluesky", "video": str(video), "caption": "Video post", "tags": ["video"],
    })

    assert result == {
        "ok": True,
        "status": "published",
        "post_id": f"at://{DID}/app.bsky.feed.post/record-key",
        "url": "https://bsky.app/profile/creator.bsky.social/post/record-key",
    }
    calls = publisher._request.call_args_list
    assert calls[1].args[:2] == (
        "https://video.bsky.app",
        "/xrpc/app.bsky.video.uploadVideo?did=did%3Aplc%3Aabcdefghijklmnopqrstuvwx",
    )
    assert calls[1].kwargs["data"] == b"video-bytes"
    assert calls[2].args[1].startswith("/xrpc/app.bsky.video.getJobStatus?")
    record = json.loads(calls[3].kwargs["data"])["record"]
    assert record["$type"] == "app.bsky.feed.post"
    assert record["embed"]["video"] == blob
    assert record["tags"] == ["video"]


def test_api_error_does_not_expose_app_password(cfg):
    publisher = BlueskyPublisher(cfg)
    publisher._opener.open = Mock(side_effect=HTTPError("https://bsky.social/xrpc", 401, "unauthorized", {}, None))
    with pytest.raises(BlueskyAPIError, match="HTTP 401") as raised:
        publisher._request("https://bsky.social", "/xrpc/com.atproto.server.createSession",
                           data=b'{"password":"app-password"}')
    assert "app-password" not in str(raised.value)

