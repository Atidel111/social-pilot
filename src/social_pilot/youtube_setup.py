"""Operator-only YouTube setup. Channel creation and naming stay in YouTube's UI."""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass
from datetime import datetime, timezone

import google_auth_httplib2
import httplib2
from google.auth.exceptions import GoogleAuthError
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaFileUpload

from .branding import BrandingError, banner_asset
from .config import Settings
from .gmail_client import YOUTUBE_SCOPE, GmailSource, scopes
from .queue import Queue
from .setup_guide import mark_done

CREATE_GUIDE = "https://support.google.com/youtube/answer/1646861"
PROFILE_GUIDE = "https://support.google.com/youtube/answer/2657964"
CHANNEL_ID = re.compile(r"UC[A-Za-z0-9_-]{22}")
# Updating the brandingSettings part can remove omitted fields. Keep the existing
# documented writable fields and stop if the response contains an unknown one.
CHANNEL_FIELDS = {
    "title", "country", "description", "defaultLanguage", "keywords",
    "trackingAnalyticsAccountId", "unsubscribedTrailer",
}


class SetupError(Exception):
    """A safe, actionable operator error with no provider secrets."""


@dataclass(frozen=True)
class Draft:
    name: str
    handle: str
    description: str
    keywords: str


def make_keywords(words: list[str]) -> str:
    parts: list[str] = []
    for word in dict.fromkeys(" ".join(w.replace('"', ' ').split()) for w in words):
        if not word:
            continue
        part = f'"{word}"' if " " in word else word
        if len(" ".join([*parts, part])) <= 500:
            parts.append(part)
    return " ".join(parts)


def load_draft(cfg: Settings) -> Draft:
    try:
        raw = json.loads((cfg.home / "brand" / "brand-kit.json").read_text(encoding="utf-8"))
        p = raw["platforms"]["youtube"]
        if not all(isinstance(p[k], str) for k in ("display_name", "handle", "description")):
            raise ValueError
        if not isinstance(p["keywords"], list) or not all(isinstance(k, str) for k in p["keywords"]):
            raise ValueError
        draft = Draft(p["display_name"].strip(), p["handle"].strip(),
                      p["description"].strip()[:1000], make_keywords(p["keywords"]))
        if not all(asdict(draft).values()):
            raise ValueError
        return draft
    except (KeyError, ValueError, TypeError, FileNotFoundError) as exc:
        raise SetupError("Missing or invalid YouTube brand kit. Run social-pilot onboard or brandkit.") from exc


def youtube_api(cfg: Settings):
    try:
        token = cfg.home / "gmail-token.json"
        saved = json.loads(token.read_text(encoding="utf-8"))
        if YOUTUBE_SCOPE not in (saved.get("scopes") or []):
            raise SetupError("YouTube consent is missing. With setup enabled, rerun social-pilot auth.")
        creds = Credentials.from_authorized_user_info(saved, [*scopes(cfg), YOUTUBE_SCOPE])
    except (ValueError, FileNotFoundError) as exc:
        raise SetupError("YouTube consent is missing or invalid. With setup enabled, rerun social-pilot auth.") from exc
    with GmailSource(cfg, creds):
        pass  # Verify the same credential's Gmail address before using it on YouTube.
    return build("youtube", "v3", cache_discovery=False, static_discovery=True,
                 http=google_auth_httplib2.AuthorizedHttp(creds, http=httplib2.Http(timeout=20), max_refresh_attempts=0))


def owned_channels(api) -> list[dict]:
    rows: list[dict] = []
    token = None
    seen: set[str] = set()
    collection = api.channels()
    while True:
        try:
            page = collection.list(part="snippet,brandingSettings", mine=True, maxResults=50,
                                   pageToken=token).execute(num_retries=0)
        except HttpError as exc:
            if not rows and exc.resp.status in {401, 403} and any(
                item.get("reason") == "youtubeSignupRequired" for item in exc.error_details
                if isinstance(item, dict)
            ):
                return []
            raise
        for row in page.get("items", []):
            if not isinstance(row.get("id"), str) or not CHANNEL_ID.fullmatch(row["id"]):
                raise SetupError("YouTube did not return a valid owned channel ID. No changes made.")
            rows.append(row)
        token = page.get("nextPageToken")
        if not token:
            return rows
        if token in seen:
            raise SetupError("YouTube returned a repeated page. No changes made.")
        seen.add(token)


def _persist(q: Queue, owner: str, phase: str, result: dict) -> dict:
    saved = {"checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), **result}
    q.set_profile(f"youtube_setup:{owner}:{phase}", json.dumps(saved, ensure_ascii=False))
    return result


def setup_status(q: Queue, cfg: Settings) -> dict:
    def read(phase: str):
        raw = q.get_profile(f"youtube_setup:{cfg.owner}:{phase}")
        return json.loads(raw) if raw else None
    return {"last_check": read("check"), "last_write": read("write")}


def _branding(row: dict) -> dict:
    settings = row.get("brandingSettings") or {}
    channel = settings.get("channel") or {}
    image = settings.get("image") or {}
    if (set(settings) - {"channel", "image"} or set(channel) - CHANNEL_FIELDS
            or set(image) - {"bannerExternalUrl"}):
        raise SetupError("Unexpected existing branding fields. Use YouTube Studio to avoid changing them.")
    # Clone existing settings, keeping a published banner and any mutable fields.
    result = {"channel": {k: v for k, v in channel.items() if k != "title"}}
    if image:
        result["image"] = dict(image)
    # If returned on the snippet only, keep the channel's existing language/country.
    for key in ("defaultLanguage", "country"):
        if key not in result["channel"] and row.get("snippet", {}).get(key):
            result["channel"][key] = row["snippet"][key]
    return result


def _preview_id(owner: str, row: dict, changes: dict, banner: dict | None) -> str:
    payload = json.dumps([owner, row.get("id"), row.get("etag"), _branding(row), changes,
                          None if banner is None else banner["sha256"]], sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _confirmed(row: dict, changes: dict) -> bool:
    channel = (row.get("brandingSettings") or {}).get("channel") or {}
    return all(channel.get(key, "") == value for key, value in changes.items())


def _banner_confirmed(row: dict, url: str) -> bool:
    image = (row.get("brandingSettings") or {}).get("image") or {}
    return image.get("bannerExternalUrl", "") == url


def _apply(q: Queue, cfg: Settings, api, row: dict, changes: dict, banner: dict | None) -> dict:
    channel = row["id"]
    fields = _branding(row)
    fields["channel"].update(changes)
    pending = {"state": "review_required", "channel_id": channel}
    _persist(q, cfg.owner, "write", pending)  # Keep a durable marker even if interrupted during the write.
    uploaded = None
    try:
        if banner is not None:
            media = MediaFileUpload(banner["path"], mimetype="image/png")
            answer = api.channelBanners().insert(body={}, media_body=media).execute(num_retries=0)
            uploaded = answer["url"]
            if not isinstance(uploaded, str) or not uploaded.startswith("https://"):
                raise SetupError("YouTube returned an unusable banner URL. Check the channel in Studio before retrying.")
            fields.setdefault("image", {})["bannerExternalUrl"] = uploaded
        api.channels().update(part="brandingSettings", body={"id": channel, "brandingSettings": fields}).execute(
            num_retries=0)
        verified = next((item for item in owned_channels(api) if item["id"] == channel), None)
    except (HttpError, OSError, GoogleAuthError, KeyError, TypeError) as exc:
        code = f" (HTTP {exc.resp.status})" if isinstance(exc, HttpError) else ""
        raise SetupError(f"YouTube update or verification failed{code}. Check the channel in Studio before retrying.") from exc
    if (verified is None or not _confirmed(verified, changes)
            or (uploaded is not None and not _banner_confirmed(verified, uploaded))):
        raise SetupError("YouTube did not confirm the requested values. Check the channel in Studio before retrying.")
    steps = {"description": "applied", "keywords": "applied",
             "banner": "applied" if uploaded is not None else "skipped_no_asset"}
    mark_done(q, "youtube", 4)  # bio/description/keywords step of the guided checklist
    if uploaded is not None:
        mark_done(q, "youtube", 5)  # artwork step; the profile picture still uploads in Studio
    return _persist(q, cfg.owner, "write", {"state": "applied", "channel_id": channel, "steps": steps})


def run_setup(q: Queue, cfg: Settings, api, draft: Draft, apply_id: str | None = None) -> dict:
    rows = owned_channels(api)
    guidance = {"name": draft.name, "handle_suggestion": draft.handle,
                "create_guide": CREATE_GUIDE, "name_and_handle_guide": PROFILE_GUIDE}
    if not rows:
        state = "manual_create"
        result = guidance
    else:
        selected = [row for row in rows if not cfg.youtube or row["id"] == cfg.youtube]
        if len(selected) != 1:
            state = "pinned_channel_not_found" if cfg.youtube else "choose_channel"
            result = guidance | {"channels": [{"id": row["id"], "name": row.get("snippet", {}).get("title", "")}
                                               for row in rows]}
        else:
            row = selected[0]
            channel = row["id"]
            fields = _branding(row)["channel"]
            changes = {"description": draft.description, "keywords": draft.keywords}
            name = row.get("snippet", {}).get("title", "")
            try:
                banner = banner_asset(cfg)
            except BrandingError as exc:
                raise SetupError(str(exc)) from exc
            preview_id = _preview_id(cfg.owner, row, changes, banner)
            result = guidance | {
                "channel_id": channel, "current_name": name, "pin_required": not bool(cfg.youtube),
                "changes": {k: {"current": fields.get(k, ""), "proposed": v} for k, v in changes.items()},
                "banner": {"current": (row.get("brandingSettings") or {}).get("image", {}).get("bannerExternalUrl"),
                           "asset": banner,
                           "note": ("No banner asset yet; run social-pilot brandassets first. The profile "
                                    "picture cannot be set through the API; upload brand/assets/logo.png in "
                                    "YouTube Studio." if banner is None else
                                    "The banner uploads on apply. The profile picture cannot be set through the "
                                    "API; upload brand/assets/logo.png in YouTube Studio.")},
                "note": ("YouTube defaults an unset channel language to English for branding updates. "
                         "To keep another language, set it in Studio before previewing again."
                         if not fields.get("defaultLanguage") else None),
                "preview_id": preview_id,
            }
            # A local banner asset is always offered: YouTube returns no image hash to compare,
            # so re-uploading the same file is the only idempotent check we have.
            state = "already_current" if _confirmed(row, changes) and banner is None else "preview"
            _persist(q, cfg.owner, "check", {"state": state, "channel_id": channel})
            if apply_id is None:
                return {"state": state, **result}
            if not cfg.youtube:
                raise SetupError("Set SOCIAL_PILOT_YOUTUBE_CHANNEL_ID to the intended channel, then preview again.")
            if preview_id != apply_id:
                raise SetupError("The preview is stale or differs from this channel. Run youtube-setup again before applying.")
            if state == "already_current":
                return {"state": state, **result}
            return _apply(q, cfg, api, row, changes, banner) | guidance
    _persist(q, cfg.owner, "check", {"state": state})
    if apply_id is not None:
        raise SetupError("No exact channel selected. Run youtube-setup without --apply and follow the instructions.")
    return {"state": state, **result}


def setup(q: Queue, cfg: Settings, apply_id: str | None = None) -> dict:
    if not cfg.youtube_setup:
        raise SetupError("Enable SOCIAL_PILOT_YOUTUBE_SETUP=1 first. See the YouTube setup section in the README.")
    draft = load_draft(cfg)
    api = youtube_api(cfg)
    try:
        return run_setup(q, cfg, api, draft, apply_id)
    finally:
        api.close()
