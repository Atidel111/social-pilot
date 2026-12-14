"""Mastodon publishing through its documented, token-authenticated REST API."""
from __future__ import annotations

import asyncio
import json
import mimetypes
import re
import secrets
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .config import Settings

MAX_VIDEO_BYTES = 20 * 1024 * 1024
MAX_CAPTION_CHARS = 500
MEDIA_TIMEOUT = 240
MEDIA_POLL_SECONDS = 2


class MastodonAPIError(RuntimeError):
    """An API request failed; error text deliberately excludes response bodies and credentials."""


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def validate_job(job: dict) -> list[str]:
    problems = []
    video = Path(str(job.get("video", "")))
    if not video.is_file():
        problems.append(f"mastodon {video.name}: video file not found")
    elif video.stat().st_size == 0:
        problems.append(f"mastodon {video.name}: video file is empty")
    elif video.stat().st_size > MAX_VIDEO_BYTES:
        problems.append(f"mastodon {video.name}: video exceeds the 20 MiB intake limit")
    caption = job.get("caption", "")
    if not isinstance(caption, str) or not caption.strip():
        problems.append("mastodon: caption is required")
    elif len(caption) > MAX_CAPTION_CHARS:
        problems.append(f"mastodon: caption exceeds {MAX_CAPTION_CHARS} characters")
    if job.get("title"):
        problems.append("mastodon: title is unsupported; include it in the caption")
    if job.get("tags"):
        problems.append("mastodon: separate tags are unsupported; include hashtags in the caption")
    if not isinstance(job.get("options", {}), dict) or job.get("options", {}):
        problems.append("mastodon: platform options are not supported")
    return problems


class MastodonPublisher:
    def __init__(self, cfg: Settings):
        self.cfg = cfg
        self._opener = build_opener(_NoRedirect)

    def _request(self, method: str, path: str, data: bytes | None = None,
                 content_type: str = "application/json") -> dict:
        request = Request(
            self.cfg.mastodon_instance + path,
            data=data,
            method=method,
            headers={
                "Authorization": f"Bearer {self.cfg.mastodon_access_token}",
                "Accept": "application/json",
                "Content-Type": content_type,
                "User-Agent": "SocialPilot/0.8",
            },
        )
        try:
            with self._opener.open(request, timeout=30) as response:
                raw = response.read(1024 * 1024 + 1)
                if len(raw) > 1024 * 1024:
                    raise MastodonAPIError("Mastodon API response exceeded 1 MiB")
        except HTTPError as exc:
            raise MastodonAPIError(f"Mastodon API returned HTTP {exc.code}") from None
        except OSError as exc:
            raise MastodonAPIError(f"Mastodon API request failed ({type(exc).__name__})") from None
        try:
            decoded = json.loads(raw)
        except (ValueError, UnicodeDecodeError):
            raise MastodonAPIError("Mastodon API returned invalid JSON") from None
        if not isinstance(decoded, dict):
            raise MastodonAPIError("Mastodon API returned an unexpected response")
        return decoded

    async def ready(self, target: str) -> bool:
        return await asyncio.to_thread(self._ready, target)

    def _ready(self, target: str) -> bool:
        if not (self.cfg.mastodon_instance and self.cfg.mastodon_access_token and target):
            return False
        try:
            account = self._request("GET", "/api/v1/accounts/verify_credentials")
        except MastodonAPIError:
            return False
        return str(account.get("id", "")) == target == self.cfg.mastodon_account_id

    async def post(self, job: dict) -> dict:
        return await asyncio.to_thread(self._post, job)

    def _post(self, job: dict) -> dict:
        problems = validate_job(job)
        if problems:
            raise ValueError("; ".join(problems))

        video = Path(job["video"])
        payload = video.read_bytes()
        boundary = secrets.token_hex(24)
        filename = re.sub(r"[^A-Za-z0-9._-]", "_", video.name) or "upload.mp4"
        mime_type = mimetypes.guess_type(video.name)[0] or "application/octet-stream"
        body = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'
            f"Content-Type: {mime_type}\r\n\r\n"
        ).encode() + payload + f"\r\n--{boundary}--\r\n".encode()
        media = self._request(
            "POST",
            "/api/v2/media",
            body,
            f"multipart/form-data; boundary={boundary}",
        )
        media_id = str(media.get("id", ""))
        if not media_id.isdigit():
            raise MastodonAPIError("Mastodon did not return a media ID")

        deadline = time.monotonic() + MEDIA_TIMEOUT
        while not media.get("url"):
            if time.monotonic() >= deadline:
                raise MastodonAPIError("Mastodon media processing timed out")
            time.sleep(MEDIA_POLL_SECONDS)
            media = self._request("GET", f"/api/v1/media/{media_id}")
            if str(media.get("id", "")) != media_id:
                raise MastodonAPIError("Mastodon returned a different media item")

        fields = {"status": job["caption"], "media_ids[]": media_id}
        scheduled_at = job.get("schedule_at")
        if scheduled_at:
            fields["scheduled_at"] = scheduled_at
        response = self._request("POST", "/api/v1/statuses", urlencode(fields).encode(),
                                 "application/x-www-form-urlencoded")
        post_id = str(response.get("id", ""))
        if not post_id.isdigit():
            raise MastodonAPIError("Mastodon did not confirm the post")
        if scheduled_at:
            return {
                "ok": True,
                "status": "scheduled",
                "post_id": post_id,
                "scheduled_for": str(response.get("scheduled_at") or scheduled_at),
                "url": "",
            }
        return {
            "ok": True,
            "status": "published",
            "post_id": post_id,
            "url": str(response.get("url") or ""),
        }
