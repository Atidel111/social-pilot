"""Optional YouTube Data API OAuth; Gmail itself uses IMAP in gmail_imap."""
from __future__ import annotations

import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from google_auth_oauthlib.flow import InstalledAppFlow

from .config import Settings

YOUTUBE_SCOPE = "https://www.googleapis.com/auth/youtube"


def scopes(cfg: Settings) -> list[str]:
    return [YOUTUBE_SCOPE] if cfg.youtube_setup else []


def authorize(cfg: Settings) -> None:
    if not cfg.youtube_setup:
        raise ValueError("YouTube Data API setup is disabled")
    cfg.home.mkdir(mode=0o700, parents=True, exist_ok=True)
    flow = InstalledAppFlow.from_client_secrets_file(
        str(cfg.home / "youtube-credentials.json"), scopes(cfg), autogenerate_code_verifier=True,
    )
    creds = flow.run_local_server(host="127.0.0.1", port=0, timeout_seconds=300, prompt="consent")
    if creds.granted_scopes is not None and not set(scopes(cfg)).issubset(creds.granted_scopes):
        raise ValueError("Consent did not grant the YouTube scope")
    temp: Path | None = None
    try:
        with NamedTemporaryFile(dir=cfg.home, delete=False, mode="w", encoding="utf-8") as file:
            temp = Path(file.name)
            temp.chmod(0o600)
            file.write(creds.to_json())
        os.replace(temp, cfg.home / "youtube-token.json")
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)
