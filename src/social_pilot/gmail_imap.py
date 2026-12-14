"""Local Gmail access over IMAP SSL; credentials never leave the configured Google mail hosts."""
from __future__ import annotations

import email
import email.utils
import getpass
import imaplib
import json
import re
import smtplib
import ssl
from contextlib import suppress
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from pathlib import Path
from tempfile import NamedTemporaryFile

from .config import Settings
from .mail_source import Attachment, BadCommand

MAX_BYTES = 20 * 1024 * 1024
MAX_MANIFEST_BYTES = 64 * 1024
MAX_RAW_COMMAND_BYTES = 28 * 1024 * 1024
MAX_MESSAGE_BYTES = 5 * 1024 * 1024
MAX_MESSAGE_TEXT = 6000
MAX_ATTACHMENTS_PER_MESSAGE = 20
MESSAGE_ID = re.compile(r"[0-9]{1,20}")
COMMAND = re.compile(r"\[pilot\](?:\s|$)", re.IGNORECASE)
QUERY = "in:sent subject:pilot has:attachment"
ALL_MAIL = '"[Gmail]/All Mail"'


def _validate_owner(owner: str) -> None:
    if not re.fullmatch(r"[^\s@<>]+@[^\s@<>]+", owner):
        raise ValueError("Set SOCIAL_PILOT_GMAIL_ACCOUNT to your primary Gmail address")


def save_credentials(cfg: Settings, password: str) -> None:
    _validate_owner(cfg.owner)
    password = password.replace(" ", "")
    if not password or len(password) > 256 or any(ord(char) < 32 for char in password):
        raise ValueError("Enter a valid Gmail app password")
    with GmailSource(cfg, password=password):
        pass

    cfg.home.mkdir(mode=0o700, parents=True, exist_ok=True)
    temp: Path | None = None
    try:
        with NamedTemporaryFile(dir=cfg.home, delete=False, mode="w", encoding="utf-8") as file:
            temp = Path(file.name)
            temp.chmod(0o600)
            json.dump({"email": cfg.owner, "app_password": password}, file)
        temp.replace(cfg.home / "gmail-imap.json")
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


def authorize(cfg: Settings) -> None:
    password = getpass.getpass(f"Gmail app password for {cfg.owner}: ")
    save_credentials(cfg, password)


class GmailSource:
    def __init__(self, cfg: Settings, *, password: str | None = None) -> None:
        _validate_owner(cfg.owner)
        self.owner = cfg.owner.lower()
        self.reply = cfg.reply
        self.live_after_ms = cfg.live_after_ms
        if password is None:
            try:
                saved = json.loads((cfg.home / "gmail-imap.json").read_text(encoding="utf-8"))
                if not isinstance(saved, dict) or not isinstance(saved.get("email"), str):
                    raise ValueError("Saved Gmail connection is invalid; reconnect with an app password")
                if saved["email"].lower() != self.owner:
                    raise ValueError("Saved Gmail account does not match SOCIAL_PILOT_GMAIL_ACCOUNT")
                password = saved["app_password"]
            except FileNotFoundError as exc:
                raise FileNotFoundError("Gmail is not connected; enter a Gmail app password first") from exc
            except (KeyError, json.JSONDecodeError) as exc:
                raise ValueError("Saved Gmail connection is invalid; reconnect with an app password") from exc
        if not isinstance(password, str) or not password:
            raise ValueError("Saved Gmail connection is invalid; reconnect with an app password")
        self._password = password
        self.imap = imaplib.IMAP4_SSL("imap.gmail.com", 993, ssl_context=ssl.create_default_context(), timeout=20)
        try:
            self.imap.login(self.owner, self._password)
            self._select_all_mail()
        except BaseException:
            with suppress(OSError, imaplib.IMAP4.error):
                self.imap.logout()
            raise

    def _select_all_mail(self) -> None:
        status, _ = self.imap.select(ALL_MAIL, readonly=True)
        if status != "OK":
            raise RuntimeError("Could not open Gmail All Mail over IMAP")

    def __enter__(self) -> GmailSource:
        return self

    def __exit__(self, *_: object) -> None:
        try:
            self.imap.logout()
        finally:
            self._password = ""

    @staticmethod
    def _quote(value: str) -> str:
        return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'

    def _search(self, query: str) -> list[str]:
        status, rows = self.imap.uid("SEARCH", "CHARSET", "UTF-8", "X-GM-RAW", self._quote(query))
        if status != "OK":
            raise RuntimeError("Gmail IMAP search failed")
        if not rows or not rows[0]:
            return []
        ids = rows[0].decode("ascii").split()
        if len(ids) > 5000:
            raise ValueError("Gmail search returned more than 5000 messages; narrow the search query")
        return ids

    def _fetch(self, uid: str, items: str, *, max_bytes: int | None = None) -> tuple[bytes, bytes]:
        if not MESSAGE_ID.fullmatch(uid):
            raise ValueError("Invalid Gmail message ID")
        if max_bytes is not None:
            status, metadata_rows = self.imap.uid("FETCH", uid, "(UID RFC822.SIZE)")
            if status != "OK":
                raise KeyError("Gmail message was not found")
            size = None
            for row in metadata_rows:
                metadata = row[0] if isinstance(row, tuple) else row
                if isinstance(metadata, bytes):
                    match = re.search(rb"RFC822\.SIZE\s+(\d+)", metadata, re.IGNORECASE)
                    if match:
                        size = int(match.group(1))
                        break
            if size is None:
                raise RuntimeError("Gmail did not provide a message size")
            if size > max_bytes:
                raise ValueError("Gmail message exceeds the configured size limit")
        status, rows = self.imap.uid("FETCH", uid, items)
        if status != "OK":
            raise KeyError("Gmail message was not found")
        for row in rows:
            if isinstance(row, tuple) and len(row) == 2 and isinstance(row[1], bytes):
                metadata, content = row
                return metadata, content
        raise KeyError("Gmail message was not found")

    @staticmethod
    def _headers(raw: bytes) -> email.message.Message:
        return BytesParser(policy=policy.default).parsebytes(raw, headersonly=True)

    def candidates(self) -> list[str]:
        return list(reversed(self._search(QUERY)))

    def profile(self) -> dict:
        status, data = self.imap.select(ALL_MAIL, readonly=True)
        if status != "OK":
            raise RuntimeError("Could not read Gmail mailbox status")
        count = int(data[0]) if data and data[0].isdigit() else 0
        return {"email": self.owner, "messages_total": count, "threads_total": None}

    def labels(self) -> list[dict]:
        status, rows = self.imap.list()
        if status != "OK":
            raise RuntimeError("Could not list Gmail labels")
        labels = []
        for row in rows or []:
            if not isinstance(row, bytes):
                continue
            match = re.search(rb' (?:\"[^\"]*\"|[^ ]+) (\".*\"|[^ ]+)$', row)
            if not match:
                continue
            name = match.group(1).strip(b'"').decode("utf-8", errors="replace")[:200]
            if name:
                labels.append({"id": name, "name": name, "type": "system" if name.startswith("[Gmail]") else "user",
                               "messages_total": None, "threads_total": None})
        return labels[:500]

    def _summary(self, uid: str, *, include_body: bool) -> dict:
        if include_body:
            _, raw = self._fetch(uid, "(UID RFC822.SIZE BODY.PEEK[])", max_bytes=MAX_MESSAGE_BYTES)
            message = BytesParser(policy=policy.default).parsebytes(raw)
        else:
            _, raw = self._fetch(uid, "(UID RFC822.SIZE BODY.PEEK[HEADER.FIELDS (SUBJECT FROM TO DATE)])")
            message = self._headers(raw)

        attachments = []
        text_parts = []
        if include_body:
            for part in message.walk():
                if part.is_multipart() or part.get_content_type() == "message/rfc822":
                    continue
                filename = str(part.get_filename() or "")[:255]
                content_type = part.get_content_type()[:100]
                if filename or part.get_content_disposition() == "attachment":
                    if len(attachments) < MAX_ATTACHMENTS_PER_MESSAGE:
                        payload = part.get_payload(decode=True) or b""
                        attachments.append({"filename": filename, "mime_type": content_type,
                                            "size": min(len(payload), MAX_BYTES)})
                    continue
                if part.get_content_type() == "text/plain":
                    payload = part.get_payload(decode=True) or b""
                    charset = part.get_content_charset() or "utf-8"
                    try:
                        text_parts.append(payload[:MAX_MESSAGE_TEXT].decode(charset, errors="replace"))
                    except LookupError:
                        text_parts.append(payload[:MAX_MESSAGE_TEXT].decode("utf-8", errors="replace"))
            body_text = "\n".join(text_parts)[:MAX_MESSAGE_TEXT]
        else:
            body_text = ""
        subject = str(message.get("Subject", ""))[:1000]
        return {
            "id": uid,
            "thread_id": "",
            "subject": subject,
            "from": str(message.get("From", ""))[:1000],
            "to": str(message.get("To", ""))[:1000],
            "date": str(message.get("Date", ""))[:1000],
            "internal_date": "",
            "snippet": body_text[:1000],
            "labels": [],
            "body_text": body_text,
            "attachments": attachments,
        }

    def search_messages(self, query: str = "", *, limit: int = 20, page_token: str | None = None) -> dict:
        query = query.strip()
        if len(query) > 300 or any(ord(char) < 32 for char in query):
            raise ValueError("Gmail search query must be at most 300 printable characters")
        query = query or "in:inbox newer_than:30d"
        if not 1 <= limit <= 50:
            raise ValueError("Gmail page size must be from 1 to 50")
        if page_token is None:
            before_uid = None
        elif MESSAGE_ID.fullmatch(page_token):
            before_uid = int(page_token)
        else:
            raise ValueError("Invalid Gmail page token")
        uids = self._search(query)
        ordered = list(reversed(uids))
        if before_uid is not None:
            ordered = [uid for uid in ordered if int(uid) < before_uid]
        selected = ordered[:limit]
        return {
            "messages": [self._summary(uid, include_body=False) for uid in selected],
            "next_page_token": selected[-1] if len(ordered) > limit else None,
            "result_size_estimate": len(ordered),
        }

    def message_summary(self, message_id: str) -> dict:
        return self._summary(message_id, include_body=True)

    def attachments(self, message_id: str) -> list[Attachment] | None:
        if message_id not in self._search(QUERY):
            return None
        metadata, raw = self._fetch(message_id, "(UID INTERNALDATE RFC822.SIZE BODY.PEEK[])",
                                    max_bytes=MAX_RAW_COMMAND_BYTES)
        message = BytesParser(policy=policy.default).parsebytes(raw)
        internal_date = re.search(rb'INTERNALDATE "([^"]+)"', metadata, re.IGNORECASE)
        if self.live_after_ms:
            if not internal_date:
                return None
            try:
                timestamp = email.utils.parsedate_to_datetime(
                    internal_date.group(1).decode("ascii"),
                ).timestamp() * 1000
            except (UnicodeError, ValueError, TypeError):
                return None
            if timestamp <= self.live_after_ms:
                return None
        subject = str(message.get("Subject", ""))
        if not COMMAND.match(subject):
            return None
        for name in ("From", "To"):
            addresses = [address.lower() for _, address in email.utils.getaddresses(message.get_all(name, []))]
            if addresses != [self.owner]:
                return None
        if message.get_all("Cc") or message.get_all("Bcc"):
            return None
        refs = []
        for part in message.walk():
            if part.is_multipart() or part.get_content_type() == "message/rfc822":
                continue
            filename = part.get_filename()
            if filename:
                refs.append((filename, part.get_payload(decode=True) or b""))
        if not refs or len(refs) > 10:
            raise BadCommand("Attach 1 manifest and 1 to 9 videos")
        if sum(len(data) for _, data in refs) > MAX_BYTES:
            raise BadCommand("Attachments exceed the 20 MiB total limit")
        out = []
        total = 0
        for name, content in refs:
            limit = MAX_MANIFEST_BYTES if name in {"jobs.json", "jobs.csv"} else MAX_BYTES
            if not 0 < len(content) <= limit:
                raise BadCommand("Attachment has invalid size")
            total += len(content)
            if total > MAX_BYTES:
                raise BadCommand("Attachments exceed the size limit")
            out.append(Attachment(name, content))
        return out

    def report(self, status: str, reference: str) -> None:
        if not self.reply:
            return
        message = EmailMessage()
        message["From"] = self.owner
        message["To"] = self.owner
        message["Subject"] = "Social Pilot status | حالة الدفعة"
        message.set_content(f"الحالة / Status: {status}\nالمرجع / Reference: {reference}\n"
                            "التفاصيل عبر social-pilot status. Run social-pilot status for details.")
        context = ssl.create_default_context()
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, context=context, timeout=20) as smtp:
            smtp.login(self.owner, self._password)
            smtp.send_message(message)
