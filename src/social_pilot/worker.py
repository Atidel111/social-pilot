"""Poll trusted commands and drain one job at a time through a publisher adapter."""
from __future__ import annotations

import hashlib
import json
import logging
import shutil
from pathlib import Path
from tempfile import mkdtemp
from typing import Protocol

from social_publish_mcp.bridge import BridgeError
from social_publish_mcp.runner import job_from_dict, validate
from social_publish_mcp.server import Service

from .bluesky import BlueskyPublisher
from .bluesky import validate_job as validate_bluesky_job
from .config import Settings
from .intake import parse_upload
from .mail_source import BadCommand, MailSource
from .mastodon import MastodonPublisher
from .mastodon import validate_job as validate_mastodon_job
from .queue import Queue

LOG = logging.getLogger(__name__)


def targets(cfg: Settings) -> dict[str, str]:
    return {"youtube": cfg.youtube, "facebook": cfg.facebook, "tiktok": cfg.tiktok,
            "mastodon": cfg.mastodon_account_id, "bluesky": cfg.bluesky_did}


def poll(source: MailSource, q: Queue, cfg: Settings) -> int:
    root = cfg.home / "media"
    root.mkdir(mode=0o700, exist_ok=True)
    accepted = 0
    for message_id in reversed(source.candidates()):
        key = hashlib.sha256(f"gmail:{cfg.owner}:{message_id}".encode()).hexdigest()
        if q.has(key):
            continue
        folder = None
        saved = False
        try:
            parts = source.attachments(message_id)
            if parts is None:
                q.record(key, "ignored")
                continue
            folder = Path(mkdtemp(dir=root)).resolve()
            jobs = parse_upload(parts, folder, cfg, q)
            saved = q.record(key, "accepted", f"{len(jobs)} job(s)", jobs=jobs, live=cfg.live, targets=targets(cfg))
            if saved:
                accepted += 1
                _notify(source, "Accepted / مقبولة", key)
        except BadCommand as exc:
            if q.record(key, "rejected", str(exc)):
                _notify(source, "Rejected / مرفوضة", key)
        finally:
            if folder is not None and not saved:
                shutil.rmtree(folder)
    return accepted


def _notify(source: MailSource, status: str, key: str) -> None:
    try:
        source.report(status, key[:12])
    except Exception as exc:
        # The write may already have landed; don't resend or disclose API details.
        LOG.warning("Status email was not confirmed for %s (%s)", key[:12], type(exc).__name__)


class Publisher(Protocol):
    async def ready(self, platform: str, target: str) -> bool: ...
    async def post(self, job: dict) -> dict: ...


class BrowserPublisher:
    def __init__(self, service: Service):
        self.service = service

    async def ready(self, platform: str, target: str) -> bool:
        try:
            status = await self.service.call("status", {})
            if not status.get("extension_connected") or status.get("version_mismatch"):
                return False
            check = (await self.service.call("check_accounts", {"platforms": [platform]}))[platform]
        except (BridgeError, OSError):
            return False
        if not check.get("logged_in"):
            return False
        if platform == "youtube":
            return check.get("detail", "").startswith(f"channel_id={target};")
        if platform == "facebook":
            # Upstream derives this from the current Business Suite page if its visible name is absent.
            return check.get("account", "") == f"asset_id={target}"
        return check.get("account", "") == target

    async def post(self, job: dict) -> dict:
        (result,) = await self.service.call("publish_batch", {"jobs": [job], "max_parallel": 1}, extension_wait=0.1)
        return result


class UnifiedPublisher:
    def __init__(self, browser: BrowserPublisher | None, mastodon: MastodonPublisher, bluesky: BlueskyPublisher):
        self.browser = browser
        self.mastodon = mastodon
        self.bluesky = bluesky

    async def ready(self, platform: str, target: str) -> bool:
        if platform == "mastodon":
            return await self.mastodon.ready(target)
        if platform == "bluesky":
            return await self.bluesky.ready(target)
        return self.browser is not None and await self.browser.ready(platform, target)

    async def post(self, job: dict) -> dict:
        if job["platform"] == "mastodon":
            return await self.mastodon.post(job)
        if job["platform"] == "bluesky":
            return await self.bluesky.post(job)
        if self.browser is None:
            raise RuntimeError("Browser publishing is not configured")
        return await self.browser.post(job)


def _check_media(job: dict, cfg: Settings) -> bool:
    path = Path(job["video"])
    return (path.is_file() and not path.is_symlink() and path.resolve().is_relative_to(cfg.home / "media"))


async def drain(q: Queue, cfg: Settings, publisher: Publisher | None, limit: int = 12) -> int:
    n = 0
    while n < limit and (row := q.peek()):
        job = json.loads(row["payload"])
        key = row["id"]
        platform = job["platform"]
        target = row["target"]
        configured_target = targets(cfg).get(platform, "")
        registered_target = q.has_account_target(platform, target)
        if row["live"] and (not cfg.live or publisher is None or not target
                            or (configured_target != target and not registered_target)):
            LOG.warning("Job %s is waiting for its original live target configuration", key)
            break
        if not _check_media(job, cfg):
            issues = ["Staged video missing or unsafe"]
        elif platform == "mastodon":
            issues = validate_mastodon_job(job)
        elif platform == "bluesky":
            issues = validate_bluesky_job(job)
        else:
            issues = validate(job_from_dict(job))
        if not issues and row["live"] and publisher is not None and not await publisher.ready(platform, target):
            LOG.warning("Job %s is waiting for a verified %s session", key, platform)
            break
        if not q.claim(key):
            break
        n += 1
        if issues:
            q.finish(key, "invalid", {"problems": issues})
        elif not row["live"]:
            q.finish(key, "validated", {"message": "Offline validation only. No upload attempted."})
        else:
            assert publisher is not None
            try:
                result = await publisher.post(job)
                state = result.get("status")
                expected = "scheduled" if job.get("schedule_at") else "published"
                confirmed = state == expected and result.get("ok") is True
                q.finish(key, state if confirmed else "review", result)
            except Exception as exc:
                LOG.warning("Live job %s stopped after an unconfirmed attempt (%s)", key, type(exc).__name__)
                q.finish(key, "review", {"message": "Outcome unconfirmed; check platform before sending again."})
    return n
