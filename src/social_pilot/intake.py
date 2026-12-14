"""Turn structured attachments into pinned publishing jobs. No paths or code from email."""
from __future__ import annotations

import json
import re
from pathlib import Path
from tempfile import TemporaryDirectory

from social_publish_mcp.models import PostJob
from social_publish_mcp.runner import duplicate_problems, job_from_dict, parse_time, validate
from social_publish_mcp.server import load_jobs_csv

from .bluesky import validate_job as validate_bluesky_job
from .config import Settings
from .gmail_client import MAX_BYTES, MAX_MANIFEST_BYTES
from .mail_source import Attachment, BadCommand
from .mastodon import validate_job as validate_mastodon_job

VIDEO = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}\.(mp4|mov)", re.IGNORECASE)
KEYS = {"video", "platform", "title", "caption", "schedule_at", "tags", "options"}
OPTION_TYPES = {
    "youtube": {"visibility": str, "made_for_kids": bool, "altered_content": bool},
    "facebook": {"allow_remix": bool},
    "tiktok": {"visibility": str, "ai_generated": bool, "allow_comments": bool},
    "mastodon": {},
    "bluesky": {},
}


def unique_object(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise BadCommand("Duplicate JSON field")
        obj[key] = value
    return obj


def parse_upload(parts: list[Attachment], folder: Path, cfg: Settings) -> list[dict]:
    files = {a.filename: a.data for a in parts}
    if len(files) != len(parts) or len({n.casefold() for n in files}) != len(parts):
        raise BadCommand("Duplicate attachment filenames")
    manifests = files.keys() & {"jobs.json", "jobs.csv"}
    if len(manifests) != 1:
        raise BadCommand("Attach exactly one jobs.json or jobs.csv")
    manifest = next(iter(manifests))
    data = files.pop(manifest)
    if not 0 < len(data) <= MAX_MANIFEST_BYTES:
        raise BadCommand("Invalid manifest size")
    if not 1 <= len(files) <= 9 or sum(map(len, files.values())) + len(data) > MAX_BYTES:
        raise BadCommand("Attach 1 to 9 videos, email payload at most 20 MiB")
    for name, content in files.items():
        if not VIDEO.fullmatch(name) or name.split('.')[0].upper() in {
            'CON', 'PRN', 'AUX', 'NUL', *(f'COM{i}' for i in range(10)), *(f'LPT{i}' for i in range(10)),
        }:
            raise BadCommand("Video names must be simple MP4/MOV filenames")
        if len(content) < 12 or content[4:8] != b"ftyp":
            raise BadCommand("Video must be an MP4/MOV file with an ftyp header")
    try:
        if manifest == "jobs.csv":
            with TemporaryDirectory() as tmp:
                p = Path(tmp) / manifest
                p.write_bytes(data)
                rows = load_jobs_csv(p)
        else:
            rows = json.loads(data.decode("utf-8-sig"), object_pairs_hook=unique_object)
            if isinstance(rows, dict) and set(rows) == {"jobs"}:
                rows = rows["jobs"]
    except (ValueError, RecursionError) as exc:
        raise BadCommand("Invalid manifest; check the documented fields and format") from exc
    if not isinstance(rows, list) or not 1 <= len(rows) <= 12:
        raise BadCommand("A batch must contain 1 to 12 jobs")
    jobs = []
    used = set()
    for i, row in enumerate(rows, 1):
        try:
            job = _job(row, files, folder, cfg)
        except (ValueError, TypeError) as exc:
            raise BadCommand(f"Job {i}: {exc}") from exc
        jobs.append(job)
        used.add(row['video'])
    if used != files.keys():
        raise BadCommand("Remove unused video attachments")
    for name, content in files.items():
        with (folder / name).open("xb") as out:
            out.write(content)
    parsed = []
    problems = []
    for i, job in enumerate(jobs, 1):
        if job["platform"] in {"mastodon", "bluesky"}:
            parsed_job = PostJob(
                platform=job["platform"],
                video=job["video"],
                caption=job.get("caption", ""),
                title=job.get("title", ""),
                tags=job.get("tags", []),
                schedule_at=parse_time(job.get("schedule_at")),
                options=job.get("options", {}),
            )
            validator = validate_mastodon_job if job["platform"] == "mastodon" else validate_bluesky_job
            problems.extend(f"Job {i}: {problem}" for problem in validator(job))
        else:
            parsed_job = job_from_dict(job)
            problems.extend(f"Job {i}: {problem}" for problem in validate(parsed_job))
        parsed.append(parsed_job)
    problems += duplicate_problems(parsed)
    if problems:
        raise BadCommand("; ".join(problems)[:2000])
    return jobs


def _job(row, files: dict, folder: Path, cfg: Settings) -> dict:
    if not isinstance(row, dict) or row.keys() - KEYS:
        raise ValueError("Unknown field or job is not an object")
    for field in ("video", "platform", "caption", "title", "schedule_at"):
        if field in row and not isinstance(row[field], str):
            raise ValueError(f"{field} must be text")
    video = row.get("video")
    if video not in files:
        raise ValueError("video must match an attached filename exactly")
    platform = row.get("platform")
    if platform not in OPTION_TYPES:
        raise ValueError("platform must be youtube, facebook, tiktok, mastodon or bluesky")
    opts = row.get("options", {})
    if not isinstance(opts, dict) or any(type(v) is not OPTION_TYPES[platform].get(k) for k, v in opts.items()):
        raise ValueError("Unsupported platform option or option type")
    configured = {"youtube": cfg.youtube, "facebook": cfg.facebook, "tiktok": cfg.tiktok,
                  "mastodon": cfg.mastodon_account_id if cfg.mastodon_access_token else "",
                  "bluesky": cfg.bluesky_did if cfg.bluesky_app_password else ""}
    if cfg.live and not configured[platform]:
        raise ValueError("Platform is not enabled and pinned in the operator configuration")
    opts = dict(opts)
    if configured[platform] and platform not in {"tiktok", "mastodon", "bluesky"}:
        key = "channel_id" if platform == "youtube" else "asset_id"
        opts[key] = configured[platform]
    if platform in {"youtube", "tiktok"} and "visibility" not in opts:
        raise ValueError("Set options.visibility explicitly")
    raw = {**row, "video": str(folder / video), "options": opts}
    if platform in {"mastodon", "bluesky"}:
        tags = row.get("tags", [])
        if not isinstance(tags, list) or any(not isinstance(tag, str) for tag in tags):
            raise ValueError("tags must be a list of strings")
        PostJob(
            platform=platform,
            video=raw["video"],
            caption=raw.get("caption", ""),
            title=raw.get("title", ""),
            tags=tags,
            schedule_at=parse_time(row.get("schedule_at")),
            options=opts,
        )
    else:
        job_from_dict(raw)  # validate tag and date types before writing files
    return raw
