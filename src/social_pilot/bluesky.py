"""Bluesky video publishing through the official AT Protocol XRPC APIs."""
from __future__ import annotations

import asyncio
import json
import mimetypes
import re
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .config import Settings

MAX_VIDEO_BYTES = 20 * 1024 * 1024
MAX_POST_CHARS = 300
VIDEO_TIMEOUT = 240
VIDEO_POLL_SECONDS = 2
VIDEO_SERVICE = "https://video.bsky.app"


class BlueskyAPIError(RuntimeError):
    """An API request failed; response details and credentials are kept private."""


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def validate_job(job: dict) -> list[str]:
    problems = []
    video = Path(str(job.get("video", "")))
    if not video.is_file():
        problems.append(f"bluesky {video.name}: video file not found")
    elif video.stat().st_size == 0:
        problems.append(f"bluesky {video.name}: video file is empty")
    elif video.stat().st_size > MAX_VIDEO_BYTES:
        problems.append(f"bluesky {video.name}: video exceeds the 20 MiB intake limit")
    elif video.suffix.casefold() != ".mp4":
        problems.append("bluesky: video must use the MP4 container")
    caption = job.get("caption", "")
    if not isinstance(caption, str):
        problems.append("bluesky: caption must be text")
    elif len(caption) > MAX_POST_CHARS:
        problems.append(f"bluesky: post text exceeds {MAX_POST_CHARS} characters")
    if job.get("schedule_at"):
        problems.append("bluesky: scheduled publishing is not supported by this connector")
    if not isinstance(job.get("tags", []), list) or any(not isinstance(tag, str) for tag in job.get("tags", [])):
        problems.append("bluesky: tags must be a list of strings")
    elif len(job.get("tags", [])) > 8:
        problems.append("bluesky: at most 8 tags are supported")
    elif any(len(tag) > 64 for tag in job.get("tags", [])):
        problems.append("bluesky: each tag must be at most 64 characters")
    if not isinstance(job.get("options", {}), dict) or job.get("options", {}):
        problems.append("bluesky: platform options are not supported")
    if job.get("title"):
        problems.append("bluesky: title is unsupported; include it in the post text")
    return problems


class BlueskyPublisher:
    def __init__(self, cfg: Settings):
        self.cfg = cfg
        self._opener = build_opener(_NoRedirect)
        self._access_jwt = ""
        self._did = ""
        self._handle = ""

    def _request(self, base: str, path: str, *, data: bytes | None = None,
                 content_type: str = "application/json", token: str = "") -> dict:
        headers = {
            "Accept": "application/json",
            "Content-Type": content_type,
            "User-Agent": "SocialPilot/0.9",
        }
        if token:
            headers["Authorization"] = f"Bearer {token}"
        request = Request(base + path, data=data, method="POST" if data is not None else "GET", headers=headers)
        try:
            with self._opener.open(request, timeout=60) as response:
                raw = response.read(1024 * 1024 + 1)
                if len(raw) > 1024 * 1024:
                    raise BlueskyAPIError("Bluesky API response exceeded 1 MiB")
        except HTTPError as exc:
            raise BlueskyAPIError(f"Bluesky API returned HTTP {exc.code}") from None
        except OSError as exc:
            raise BlueskyAPIError(f"Bluesky API request failed ({type(exc).__name__})") from None
        try:
            result = json.loads(raw)
        except (ValueError, UnicodeDecodeError):
            raise BlueskyAPIError("Bluesky API returned invalid JSON") from None
        if not isinstance(result, dict):
            raise BlueskyAPIError("Bluesky API returned an unexpected response")
        return result

    def _login(self) -> bool:
        if not (self.cfg.bluesky_identifier and self.cfg.bluesky_app_password and self.cfg.bluesky_did):
            return False
        session = self._request(
            self.cfg.bluesky_service_url,
            "/xrpc/com.atproto.server.createSession",
            data=json.dumps({
                "identifier": self.cfg.bluesky_identifier,
                "password": self.cfg.bluesky_app_password,
            }).encode(),
        )
        did = str(session.get("did", ""))
        access_jwt = str(session.get("accessJwt", ""))
        handle = str(session.get("handle", ""))
        if did != self.cfg.bluesky_did or not access_jwt or not re.fullmatch(r"[a-z0-9.-]{1,253}", handle):
            self._access_jwt = self._did = self._handle = ""
            return False
        self._did = did
        self._handle = handle
        self._access_jwt = access_jwt
        return True

    async def ready(self, target: str) -> bool:
        return await asyncio.to_thread(self._ready, target)

    def _ready(self, target: str) -> bool:
        if not target or target != self.cfg.bluesky_did:
            return False
        try:
            return self._login()
        except BlueskyAPIError:
            return False

    async def post(self, job: dict) -> dict:
        return await asyncio.to_thread(self._post, job)

    def _post(self, job: dict) -> dict:
        problems = validate_job(job)
        if problems:
            raise ValueError("; ".join(problems))
        if not self._access_jwt and not self._login():
            raise BlueskyAPIError("Bluesky account identity did not match the pinned account")

        payload = Path(job["video"]).read_bytes()
        video_path = Path(job["video"])
        upload_path = "/xrpc/app.bsky.video.uploadVideo?" + urlencode({"did": self._did})
        uploaded = self._request(
            VIDEO_SERVICE,
            upload_path,
            data=payload,
            content_type=mimetypes.guess_type(video_path.name)[0] or "video/mp4",
            token=self._access_jwt,
        )
        status = uploaded.get("jobStatus")
        job_id = str(status.get("jobId", "")) if isinstance(status, dict) else ""
        if not job_id:
            raise BlueskyAPIError("Bluesky did not return a video processing job ID")

        deadline = time.monotonic() + VIDEO_TIMEOUT
        while True:
            if time.monotonic() >= deadline:
                raise BlueskyAPIError("Bluesky video processing timed out")
            result = self._request(
                VIDEO_SERVICE,
                "/xrpc/app.bsky.video.getJobStatus?" + urlencode({"jobId": job_id}),
                token=self._access_jwt,
            )
            status = result.get("jobStatus")
            if not isinstance(status, dict) or status.get("jobId") != job_id:
                raise BlueskyAPIError("Bluesky returned an unexpected video job status")
            state = status.get("state")
            if state == "JOB_STATE_COMPLETED":
                blob = status.get("blob")
                if not isinstance(blob, dict):
                    raise BlueskyAPIError("Bluesky completed video processing without a blob")
                break
            if state == "JOB_STATE_FAILED":
                raise BlueskyAPIError("Bluesky could not process the uploaded video")
            time.sleep(VIDEO_POLL_SECONDS)

        record = {
            "$type": "app.bsky.feed.post",
            "text": job.get("caption", ""),
            "createdAt": time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime()),
            "embed": {
                "$type": "app.bsky.embed.video",
                "video": blob,
            },
        }
        tags = job.get("tags", [])
        if tags:
            record["tags"] = tags
        created = self._request(
            self.cfg.bluesky_service_url,
            "/xrpc/com.atproto.repo.createRecord",
            data=json.dumps({
                "repo": self._did,
                "collection": "app.bsky.feed.post",
                "record": record,
            }).encode(),
            token=self._access_jwt,
        )
        uri = str(created.get("uri", ""))
        if not uri.startswith(f"at://{self._did}/app.bsky.feed.post/"):
            raise BlueskyAPIError("Bluesky did not confirm the post record")
        rkey = uri.rsplit("/", 1)[-1]
        return {
            "ok": True,
            "status": "published",
            "post_id": uri,
            "url": f"https://bsky.app/profile/{self._handle}/post/{rkey}",
        }
