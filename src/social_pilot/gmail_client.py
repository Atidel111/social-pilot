"""Private, in-process Gmail REST adapter using Google OAuth desktop consent."""
from __future__ import annotations

import base64
import binascii
import html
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
MESSAGE_ID = re.compile(r"[A-Za-z0-9_-]{1,200}")
MAX_MESSAGE_TEXT = 6000
MAX_ATTACHMENTS_PER_MESSAGE = 20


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
            profile = self.api.users().getProfile(userId="me").execute(num_retries=2)
            if profile["emailAddress"].lower() != self.owner:
                raise ValueError("Connected Gmail account does not match SOCIAL_PILOT_GMAIL_ACCOUNT")
            self._profile = profile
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

    def profile(self) -> dict:
        profile = self._profile
        return {
            "email": self.owner,
            "messages_total": int(profile.get("messagesTotal", 0)),
            "threads_total": int(profile.get("threadsTotal", 0)),
        }

    def labels(self) -> list[dict]:
        data = self.api.users().labels().list(userId="me").execute(num_retries=2)
        return [
            {
                "id": str(label.get("id", "")),
                "name": str(label.get("name", ""))[:200],
                "type": str(label.get("type", "")),
                "messages_total": int(label.get("messagesTotal", 0)),
                "threads_total": int(label.get("threadsTotal", 0)),
            }
            for label in data.get("labels", [])[:500]
            if label.get("id") and label.get("name")
        ]

    def search_messages(self, query: str = "", *, limit: int = 20, page_token: str | None = None) -> dict:
        query = query.strip()
        if len(query) > 300 or any(ord(char) < 32 for char in query):
            raise ValueError("Gmail search query must be at most 300 printable characters")
        query = query or "in:inbox newer_than:30d"
        if not 1 <= limit <= 50:
            raise ValueError("Gmail page size must be from 1 to 50")
        if page_token is not None and (len(page_token) > 2000 or any(ord(c) < 32 for c in page_token)):
            raise ValueError("Invalid Gmail page token")
        request = self.api.users().messages().list(
            userId="me",
            q=query,
            maxResults=limit,
            pageToken=page_token,
            includeSpamTrash=False,
        )
        data = request.execute(num_retries=2)
        messages = data.get("messages", [])
        return {
            "messages": [self.message_summary(item["id"]) for item in messages if item.get("id")],
            "next_page_token": data.get("nextPageToken"),
            "result_size_estimate": int(data.get("resultSizeEstimate", len(messages))),
        }

    def message_summary(self, message_id: str) -> dict:
        if not MESSAGE_ID.fullmatch(message_id):
            raise ValueError("Invalid Gmail message ID")
        message = self.api.users().messages().get(
            userId="me", id=message_id, format="full",
        ).execute(num_retries=2)
        payload = message.get("payload", {})
        headers = payload.get("headers", [])

        def header(name: str) -> str:
            return next((str(item.get("value", ""))[:1000] for item in headers
                         if str(item.get("name", "")).casefold() == name.casefold()), "")

        attachments = []
        text_parts = []
        text_size = 0
        stack = [payload]
        while stack:
            part = stack.pop()
            mime_type = str(part.get("mimeType", "")).casefold()
            if mime_type.startswith("multipart/"):
                stack.extend(reversed(part.get("parts", [])))
                continue
            if mime_type == "message/rfc822":
                continue
            filename = str(part.get("filename", ""))[:255]
            body = part.get("body", {})
            if filename or body.get("attachmentId"):
                if len(attachments) < MAX_ATTACHMENTS_PER_MESSAGE:
                    attachments.append({
                        "filename": filename,
                        "mime_type": mime_type[:100],
                        "size": max(0, min(int(body.get("size", 0)), MAX_BYTES)),
                    })
                continue
            encoded = body.get("data")
            if mime_type != "text/plain" or not isinstance(encoded, str) or not encoded or text_size >= MAX_MESSAGE_TEXT:
                continue
            try:
                encoded_limit = 4 * ((MAX_MESSAGE_TEXT - text_size + 2) // 3)
                encoded = encoded[:encoded_limit]
                decoded = base64.b64decode(encoded + "=" * (-len(encoded) % 4), altchars=b"-_", validate=True)
                decoded = decoded[:MAX_MESSAGE_TEXT - text_size]
            except (ValueError, binascii.Error, UnicodeError):
                continue
            text_parts.append(decoded.decode("utf-8", errors="replace"))
            text_size += len(decoded)
        text_body = "\n".join(text_parts)[:MAX_MESSAGE_TEXT]
        return {
            "id": str(message.get("id", message_id)),
            "thread_id": str(message.get("threadId", "")),
            "subject": header("subject"),
            "from": header("from"),
            "to": header("to"),
            "date": header("date"),
            "internal_date": str(message.get("internalDate", "")),
            "snippet": html.unescape(str(message.get("snippet", "")))[:1000],
            "labels": [str(label)[:200] for label in message.get("labelIds", [])[:100]],
            "body_text": text_body,
            "attachments": attachments,
        }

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
