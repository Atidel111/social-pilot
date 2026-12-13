"""Operator configuration. No Gmail-supplied value changes these settings."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    home: Path
    owner: str = ""
    poll_seconds: int = 3600
    live: bool = False
    reply: bool = False
    live_after_ms: int = 0
    youtube: str = ""
    facebook: str = ""
    tiktok: str = ""

    @classmethod
    def from_env(cls) -> Settings:
        def flag(key: str) -> bool:
            value = os.environ.get(key, "0")
            if value not in {"0", "1"}:
                raise ValueError(f"{key} must be 0 or 1")
            return value == "1"

        interval = int(os.environ.get("SOCIAL_PILOT_POLL_SECONDS", "3600"))
        if interval < 60:
            raise ValueError("Polling interval must be at least 60 seconds")
        live = flag("SOCIAL_PILOT_LIVE")
        live_after_ms = 0
        if live:
            after = datetime.fromisoformat(os.environ.get("SOCIAL_PILOT_LIVE_AFTER", "").replace("Z", "+00:00"))
            if after.utcoffset() is None:
                raise ValueError("SOCIAL_PILOT_LIVE_AFTER must be ISO 8601 with an offset")
            live_after_ms = int(after.timestamp() * 1000)
        settings = cls(
            home=Path(os.environ.get("SOCIAL_PILOT_HOME") or Path.home() / ".social-pilot").expanduser().resolve(),
            owner=os.environ.get("SOCIAL_PILOT_GMAIL_ACCOUNT", "").strip().lower(),
            poll_seconds=interval, live=live, reply=flag("SOCIAL_PILOT_REPLY"), live_after_ms=live_after_ms,
            youtube=os.environ.get("SOCIAL_PILOT_YOUTUBE_CHANNEL_ID", "").strip(),
            facebook=os.environ.get("SOCIAL_PILOT_FACEBOOK_ASSET_ID", "").strip(),
            tiktok=os.environ.get("SOCIAL_PILOT_TIKTOK_ACCOUNT", "").strip(),
        )
        if settings.youtube and not re.fullmatch(r"UC[A-Za-z0-9_-]{22}", settings.youtube):
            raise ValueError("Invalid configured YouTube channel ID")
        if settings.facebook and not re.fullmatch(r"[0-9]{1,32}", settings.facebook):
            raise ValueError("Invalid configured Facebook asset ID")
        return settings
