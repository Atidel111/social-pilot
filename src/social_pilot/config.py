"""Operator configuration. No Gmail-supplied value changes these settings."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

LLM_PROVIDERS = {"none", "openai-compatible"}
IMAGE_PROVIDERS = {"none", "openai-compatible"}
VPN_PROVIDERS = {"none", "warp", "vpngate"}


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
    mastodon_instance: str = ""
    mastodon_access_token: str = ""
    mastodon_account_id: str = ""
    bluesky_service_url: str = "https://bsky.social"
    bluesky_identifier: str = ""
    bluesky_app_password: str = ""
    bluesky_did: str = ""
    llm_provider: str = "none"
    llm_api_key: str = ""
    llm_base_url: str = "https://api.openai.com/v1"
    llm_model: str = "gpt-4o-mini"
    llm_timeout: int = 30
    image_provider: str = "none"
    image_model: str = "gpt-image-1"
    youtube_setup: bool = False
    zero_touch: bool = False
    youtube_approved_preview_id: str = ""
    vpn_provider: str = "none"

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
            mastodon_instance=os.environ.get("SOCIAL_PILOT_MASTODON_INSTANCE", "").strip().rstrip("/"),
            mastodon_access_token=os.environ.get("SOCIAL_PILOT_MASTODON_ACCESS_TOKEN", "").strip(),
            mastodon_account_id=os.environ.get("SOCIAL_PILOT_MASTODON_ACCOUNT_ID", "").strip(),
            bluesky_service_url=os.environ.get("SOCIAL_PILOT_BLUESKY_SERVICE_URL", "https://bsky.social").strip().rstrip("/"),
            bluesky_identifier=os.environ.get("SOCIAL_PILOT_BLUESKY_IDENTIFIER", "").strip(),
            bluesky_app_password=os.environ.get("SOCIAL_PILOT_BLUESKY_APP_PASSWORD", "").strip(),
            bluesky_did=os.environ.get("SOCIAL_PILOT_BLUESKY_DID", "").strip(),
            llm_provider=os.environ.get("SOCIAL_PILOT_LLM_PROVIDER", "none").strip().lower(),
            llm_api_key=os.environ.get("SOCIAL_PILOT_LLM_API_KEY", "").strip(),
            llm_base_url=os.environ.get("SOCIAL_PILOT_LLM_BASE_URL", "https://api.openai.com/v1").strip(),
            llm_model=os.environ.get("SOCIAL_PILOT_LLM_MODEL", "gpt-4o-mini").strip(),
            image_provider=os.environ.get("SOCIAL_PILOT_IMAGE_PROVIDER", "none").strip().lower(),
            image_model=os.environ.get("SOCIAL_PILOT_IMAGE_MODEL", "gpt-image-1").strip(),
            youtube_setup=flag("SOCIAL_PILOT_YOUTUBE_SETUP"),
            zero_touch=flag("SOCIAL_PILOT_ZERO_TOUCH"),
            youtube_approved_preview_id=os.environ.get("SOCIAL_PILOT_YOUTUBE_APPROVED_PREVIEW_ID", "").strip(),
            vpn_provider=os.environ.get("SOCIAL_PILOT_VPN", "none").strip().lower(),
            llm_timeout=int(os.environ.get("SOCIAL_PILOT_LLM_TIMEOUT", "30")),
        )
        if settings.vpn_provider not in VPN_PROVIDERS:
            raise ValueError(f"SOCIAL_PILOT_VPN must be one of: {', '.join(sorted(VPN_PROVIDERS))}")
        if settings.youtube and not re.fullmatch(r"UC[A-Za-z0-9_-]{22}", settings.youtube):
            raise ValueError("Invalid configured YouTube channel ID")
        if settings.facebook and not re.fullmatch(r"[0-9]{1,32}", settings.facebook):
            raise ValueError("Invalid configured Facebook asset ID")
        mastodon_values = (settings.mastodon_instance, settings.mastodon_access_token, settings.mastodon_account_id)
        if any(mastodon_values) and not all(mastodon_values):
            raise ValueError("Configure Mastodon instance, access token and account ID together")
        if settings.mastodon_instance:
            instance = urlparse(settings.mastodon_instance)
            if (instance.scheme != "https" or not instance.hostname or instance.username or instance.password
                    or instance.path not in {"", "/"} or instance.query or instance.fragment):
                raise ValueError("SOCIAL_PILOT_MASTODON_INSTANCE must be an HTTPS instance origin")
            if not re.fullmatch(r"[0-9]{1,32}", settings.mastodon_account_id):
                raise ValueError("Invalid configured Mastodon account ID")
        bluesky_values = (settings.bluesky_identifier, settings.bluesky_app_password, settings.bluesky_did)
        if any(bluesky_values) and not all(bluesky_values):
            raise ValueError("Configure Bluesky identifier, app password and account DID together")
        service = urlparse(settings.bluesky_service_url)
        if (service.scheme != "https" or not service.hostname or service.username or service.password
                or service.path not in {"", "/"} or service.query or service.fragment):
            raise ValueError("SOCIAL_PILOT_BLUESKY_SERVICE_URL must be an HTTPS service origin")
        if settings.bluesky_did and not re.fullmatch(r"did:(?:plc|web):[A-Za-z0-9._:%-]+", settings.bluesky_did):
            raise ValueError("Invalid configured Bluesky DID")
        if settings.llm_provider not in LLM_PROVIDERS:
            raise ValueError(f"SOCIAL_PILOT_LLM_PROVIDER must be one of: {', '.join(sorted(LLM_PROVIDERS))}")
        if settings.llm_provider == "openai-compatible":
            if not settings.llm_api_key:
                raise ValueError("SOCIAL_PILOT_LLM_API_KEY is required for the openai-compatible provider")
            host = urlparse(settings.llm_base_url)
            if host.scheme != "https" and host.hostname not in {"127.0.0.1", "localhost", "::1"}:
                raise ValueError("SOCIAL_PILOT_LLM_BASE_URL must be HTTPS (plain HTTP is allowed only for localhost)")
            if not 1 <= settings.llm_timeout <= 120:
                raise ValueError("SOCIAL_PILOT_LLM_TIMEOUT must be 1-120 seconds")
        if settings.image_provider not in IMAGE_PROVIDERS:
            raise ValueError(f"SOCIAL_PILOT_IMAGE_PROVIDER must be one of: {', '.join(sorted(IMAGE_PROVIDERS))}")
        if settings.image_provider == "openai-compatible":
            if not settings.llm_api_key:
                raise ValueError("SOCIAL_PILOT_LLM_API_KEY is required for the openai-compatible image provider")
            host = urlparse(settings.llm_base_url)
            if host.scheme != "https" and host.hostname not in {"127.0.0.1", "localhost", "::1"}:
                raise ValueError("SOCIAL_PILOT_LLM_BASE_URL must be HTTPS (plain HTTP is allowed only for localhost)")
            if not settings.image_model:
                raise ValueError("SOCIAL_PILOT_IMAGE_MODEL must not be empty")
        return settings
