"""Private, in-process Gmail REST adapter using Google OAuth desktop consent."""
from __future__ import annotations

import base64
import os
import re
from email.message import EmailMessage
from email.utils import getaddresses
from pathlib import Path
from tempfile import NamedTemporaryFile

import google_auth_httplib2
import httplib2
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

from .config import Settings
from .mail_source import Attachment, BadCommand

YOUTUBE_SCOPE = "https://www.googleapis.com/auth/youtube"

MAX_BYTES = 20 * 1024 * 1024
MAX_MANIFEST_BYTES = 64 * 1024
COMMAND = re.compile(r"\[pilot\](?:\s|$)", re.IGNORECASE)
QUERY = 'in:sent subject:pilot has:attachment'


def scopes(cfg: Settings) -> list[str]:
    out = ["https://www.googleapis.com/auth/gmail.readonly"]
    if cfg.reply:
        out.append("https://www.googleapis.com/auth/gmail.send")
    return out


def requested_scopes(cfg: Settings) -> list[str]:
    return scopes(cfg) + ([YOUTUBE_SCOPE] if cfg.youtube_setup else [])


def authorize(cfg: Settings) -> None:
    cfg.home.mkdir(mode=0o700, parents=True, exist_ok=True)
    flow = InstalledAppFlow.from_client_secrets_file(str(cfg.home / "credentials.json"), requested_scopes(cfg),
                                                     autogenerate_code_verifier=True)
    creds = flow.run_local_server(host="127.0.0.1", port=0, timeout_seconds=300, prompt="consent")
    save_authorization(cfg, creds)


def save_authorization(cfg: Settings, creds: Credentials) -> None:
    requested = requested_scopes(cfg)
    if creds.granted_scopes is not None and not set(requested).issubset(creds.granted_scopes):
        raise ValueError("Consent did not grant all requested scopes")
    with GmailSource(cfg, creds):  # confirm the account before replacing any saved token
        pass
    temp: Path | None = None
    try:
        with NamedTemporaryFile(dir=cfg.home, delete=False, mode="w", encoding="utf-8") as fp:
            temp = Path(fp.name)
            fp.write(creds.to_json())
        os.replace(temp, cfg.home / "gmail-token.json")
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


class GmailSource:
    def __init__(self, cfg: Settings, creds: Credentials | None = None) -> None:
        if not re.fullmatch(r"[^\s@<>]+@[^\s@<>]+", cfg.owner):
            raise ValueError("Set SOCIAL_PILOT_GMAIL_ACCOUNT to your primary Gmail address")
        if creds is None:
            creds = Credentials.from_authorized_user_file(str(cfg.home / "gmail-token.json"), scopes(cfg))
        self.api = build("gmail", "v1", http=google_auth_httplib2.AuthorizedHttp(creds, http=httplib2.Http(timeout=20)),
                         cache_discovery=False, static_discovery=True)
        self.owner = cfg.owner
        self.reply = cfg.reply
        self.live_after_ms = cfg.live_after_ms
        try:
            profile = self.api.users().getProfile(userId="me").execute()
            if profile["emailAddress"].lower() != self.owner:
                raise ValueError("Connected Gmail account does not match SOCIAL_PILOT_GMAIL_ACCOUNT")
        except BaseException:
            self.api.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.api.close()

    def candidates(self) -> list[str]:
        token = None
        seen_tokens = set()
        ids = []
        messages = self.api.users().messages()
        while True:
            data = messages.list(userId="me", labelIds=["SENT"], q=QUERY,
                                 pageToken=token, maxResults=100).execute(num_retries=2)
            ids.extend(row["id"] for row in data.get("messages", []))
            token = data.get("nextPageToken")
            if not token:
                return ids
            if token in seen_tokens:
                raise RuntimeError("Unexpected repeated Gmail page token")
            seen_tokens.add(token)

    def attachments(self, message_id: str) -> list[Attachment] | None:
        messages = self.api.users().messages()
        try:
            msg = messages.get(userId="me", id=message_id, format="full").execute(num_retries=2)
        except HttpError as exc:
            if exc.resp.status == 404:
                return None
            raise
        if self.live_after_ms and int(msg.get("internalDate", 0)) <= self.live_after_ms:
            return None
        labels = set(msg.get("labelIds", []))
        if "SENT" not in labels or labels & {"DRAFT", "TRASH", "SPAM"}:
            return None
        payload = msg["payload"]
        headers = payload.get("headers", [])
        def values(name: str) -> list[str]:
            return [h["value"] for h in headers if h["name"].lower() == name]

        subjects = values("subject")
        if len(subjects) != 1 or not COMMAND.match(subjects[0]):
            return None
        for name in ("from", "to"):
            if [addr.lower() for _, addr in getaddresses(values(name))] != [self.owner]:
                return None
        if values("cc") or values("bcc"):
            return None
        refs = []
        stack = [payload]
        while stack:
            part = stack.pop()
            mime = part.get("mimeType", "")
            if mime == "message/rfc822":  # forwarded email never supplies commands
                continue
            if mime.startswith("multipart/"):
                stack.extend(part.get("parts", []))
                continue
            name = part.get("filename", "")
            if name:
                refs.append((name, part.get("body", {})))
        if not refs or len(refs) > 10:
            raise BadCommand("Attach 1 manifest and 1 to 9 videos")
        if sum(x.get("size", 0) for _, x in refs) > MAX_BYTES:
            raise BadCommand("Attachments exceed the 20 MiB total limit")
        out = []
        total = 0
        for name, body in refs:
            limit = MAX_MANIFEST_BYTES if name in {"jobs.json", "jobs.csv"} else MAX_BYTES
            if not 0 < body.get("size", 0) <= limit:
                raise BadCommand("Attachment has invalid size")
            if "attachmentId" in body:
                body = messages.attachments().get(userId="me", messageId=message_id,
                                                  id=body["attachmentId"]).execute(num_retries=2)
            raw = body.get("data", "")
            if not raw or len(raw) > 4 * ((limit + 2) // 3):
                raise BadCommand("Attachment has missing or oversized data")
            try:
                content = base64.b64decode(raw + "=" * (-len(raw) % 4), altchars=b"-_", validate=True)
            except ValueError as exc:
                raise BadCommand("Attachment encoding is invalid") from exc
            total += len(content)
            if len(content) > limit or total > MAX_BYTES:
                raise BadCommand("Attachments exceed the size limit")
            out.append(Attachment(name, content))
        return out

    def report(self, status: str, reference: str) -> None:
        if not self.reply:
            return
        msg = EmailMessage()
        msg["From"] = self.owner
        msg["To"] = self.owner
        msg["Subject"] = "Social Pilot status | حالة الدفعة"
        msg.set_content(f"الحالة / Status: {status}\nالمرجع / Reference: {reference}\n"
                        "التفاصيل عبر social-pilot status. Run social-pilot status for details.")
        self.api.users().messages().send(userId="me", body={
            "raw": base64.urlsafe_b64encode(msg.as_bytes()).decode("ascii"),
        }).execute()
