from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from social_pilot.config import Settings
from social_pilot.gmail_client import GmailSource, scopes
from social_pilot.intake import parse_upload
from social_pilot.mail_source import Attachment, BadCommand
from social_pilot.queue import Queue
from social_pilot.worker import BrowserPublisher, UnifiedPublisher, drain, poll

VIDEO = Attachment("demo.mp4", b"\x00\x00\x00\x18ftypmp42")
JOB = {"video": VIDEO.filename, "platform": "youtube", "title": "شرح", "options": {"visibility": "private"}}
TARGET = "UC" + "A" * 22


def pack(*jobs):
    return [Attachment("jobs.json", json.dumps({"jobs": jobs}).encode()), VIDEO]


class Mail:
    def __init__(self, *batches):
        self.messages = {str(i): b for i, b in enumerate(batches)}
        self.receipts = []

    def candidates(self):
        return list(reversed(self.messages))

    def attachments(self, mid):
        return self.messages[mid]

    def report(self, state, ref):
        self.receipts.append((state, ref))


class Publisher:
    def __init__(self, *, online=True, fail=False):
        self.online, self.fail, self.calls = online, fail, []

    async def ready(self, platform, target):
        assert platform == "youtube" and target == TARGET
        return self.online

    async def post(self, job):
        self.calls.append(job)
        if self.fail:
            raise TimeoutError
        return {"ok": True, "status": "scheduled" if job.get("schedule_at") else "published"}


def test_preview_keeps_mode_after_live_switch(tmp_path):
    cfg = Settings(tmp_path)
    q = Queue(cfg.home)
    source = Mail(pack(JOB), pack({**JOB, "caption_file": "/etc/passwd"}))
    assert poll(source, q, cfg) == 1
    assert poll(source, q, cfg) == 0
    assert [s.split()[0] for s, _ in source.receipts] == ["Accepted", "Rejected"]
    assert q.status()["counts"] == {"queued": 1}
    assert len(list((tmp_path / "media").iterdir())) == 1


async def test_preview_drains_without_publishing(tmp_path):
    cfg = Settings(tmp_path)
    q = Queue(cfg.home)
    poll(Mail(pack(JOB)), q, cfg)
    pub = Publisher()
    assert await drain(q, replace(cfg, live=True, youtube=TARGET), pub) == 1
    assert q.status()["counts"] == {"validated": 1}
    assert pub.calls == []


async def test_live_waits_for_config_and_reconnect(tmp_path):
    cfg = Settings(tmp_path, live=True, youtube=TARGET)
    q = Queue(cfg.home)
    poll(Mail(pack(JOB)), q, cfg)
    pub = Publisher(online=False)
    assert await drain(q, replace(cfg, youtube="UC" + "X" * 22), pub) == 0
    assert await drain(q, cfg, pub) == 0
    pub.online = True
    assert await drain(q, cfg, pub) == 1
    assert q.status()["counts"] == {"published": 1}
    assert pub.calls[0]["options"]["channel_id"] == TARGET


async def test_registered_account_can_be_selected_per_job(tmp_path):
    cfg = Settings(tmp_path, live=True)
    q = Queue(cfg.home)
    account_id = q.add_account("youtube", "Second channel", TARGET)
    manifest_job = {**JOB, "account": account_id}
    assert poll(Mail(pack(manifest_job)), q, cfg) == 1
    with q.connect() as db:
        saved = db.execute("SELECT payload,target FROM jobs WHERE id=1").fetchone()
    assert saved["target"] == TARGET
    assert json.loads(saved["payload"])["options"]["channel_id"] == TARGET
    assert "account" not in json.loads(saved["payload"])

    publisher = Publisher()
    assert await drain(q, cfg, publisher) == 1
    assert q.status()["counts"] == {"published": 1}


async def test_uncertain_write_stops_queue_without_retry(tmp_path):
    cfg = Settings(tmp_path, live=True, youtube=TARGET)
    q = Queue(cfg.home)
    poll(Mail(pack(JOB), pack(JOB)), q, cfg)
    pub = Publisher(fail=True)
    assert await drain(q, cfg, pub) == 1
    assert await drain(q, cfg, pub) == 0
    assert q.status()["counts"] == {"queued": 1, "review": 1}
    assert len(pub.calls) == 1
    assert q.dismiss(1)
    pub.fail = False
    assert await drain(q, cfg, pub) == 1
    assert q.status()["counts"] == {"dismissed": 1, "published": 1}


def test_running_job_survives_reopen(tmp_path):
    cfg = Settings(tmp_path)
    q = Queue(cfg.home)
    poll(Mail(pack(JOB), pack(JOB)), q, cfg)
    assert q.claim(1)
    other = Queue(cfg.home)
    assert other.peek() is None and not other.claim(2)
    assert other.dismiss(1)
    assert other.peek()["id"] == 2


@pytest.mark.parametrize("patch", [
    {"video": "../../demo.mp4"}, {"video": "https://example.invalid/demo.mp4"},
    {"options": {"visibility": "private", "channel_id": TARGET}}, {"options": {}},
    {"options": {"visibility": "private", "made_for_kids": "false"}},
    {"schedule_at": "2030-01-01T17:00"}, {"title": "<bad>"}, {"title": ""},
    {"tags": [1]}, {"platform": "z"}, {"caption_file": "secret"}, {"platform": []},
])
def test_rejects_unsafe_and_invalid_fields(tmp_path, patch):
    with pytest.raises(BadCommand):
        parse_upload(pack({**JOB, **patch}), tmp_path, Settings(tmp_path))


def test_csv_and_duplicates(tmp_path):
    data = Path("examples/jobs.csv").read_bytes()
    assert parse_upload([Attachment("jobs.csv", data), VIDEO], tmp_path, Settings(tmp_path))[0]["title"]
    folder = tmp_path / "second"
    folder.mkdir()
    with pytest.raises(BadCommand, match="twice"):
        parse_upload(pack(JOB, JOB), folder, Settings(tmp_path))


def test_mastodon_intake_pins_the_configured_account(tmp_path):
    cfg = Settings(
        tmp_path,
        mastodon_instance="https://mastodon.example",
        mastodon_access_token="secret",
        mastodon_account_id="123456789012345",
    )
    job = {"video": VIDEO.filename, "platform": "mastodon", "caption": "منشور"}
    parsed = parse_upload(pack(job), tmp_path, cfg)
    assert parsed[0]["platform"] == "mastodon"
    assert parsed[0]["options"] == {}


def test_bluesky_intake_pins_the_configured_did(tmp_path):
    cfg = Settings(
        tmp_path,
        bluesky_identifier="creator.bsky.social",
        bluesky_app_password="secret",
        bluesky_did="did:plc:abcdefghijklmnopqrstuvwx",
    )
    job = {"video": VIDEO.filename, "platform": "bluesky", "caption": "منشور"}
    parsed = parse_upload(pack(job), tmp_path, cfg)
    assert parsed[0]["platform"] == "bluesky"
    assert parsed[0]["options"] == {}


async def test_bluesky_live_queue_uses_verified_api_publisher(tmp_path):
    did = "did:plc:abcdefghijklmnopqrstuvwx"
    cfg = Settings(
        tmp_path, live=True, bluesky_identifier="creator.bsky.social",
        bluesky_app_password="secret", bluesky_did=did,
    )
    q = Queue(cfg.home)
    poll(Mail(pack({"video": VIDEO.filename, "platform": "bluesky", "caption": "post"})), q, cfg)

    class DirectPublisher:
        async def ready(self, target):
            return target == did

        async def post(self, job):
            assert job["platform"] == "bluesky"
            return {"ok": True, "status": "published"}

    class BlueskyAdapter:
        def __init__(self):
            self.publisher = DirectPublisher()

        async def ready(self, target):
            return await self.publisher.ready(target)

        async def post(self, job):
            return await self.publisher.post(job)

    unified = UnifiedPublisher(None, object(), BlueskyAdapter())
    assert await drain(q, cfg, unified) == 1
    assert q.status()["counts"] == {"published": 1}


def test_invalid_attachment_sets(tmp_path):
    command = pack(JOB)
    for batch in [command + [VIDEO], [command[0], Attachment(VIDEO.filename, b"bad")],
                  command + [Attachment("/tmp/x.mp4", VIDEO.data)], [VIDEO], command + [Attachment("x.mov", VIDEO.data)]]:
        with pytest.raises(BadCommand):
            parse_upload(batch, tmp_path, Settings(tmp_path))


def fake_gmail():
    source = object.__new__(GmailSource)
    source.owner = "owner@example.com"
    source.reply = True
    source.live_after_ms = 0
    source.api = MagicMock()
    return source, source.api.users().messages()


def msg(*, labels=("SENT",), sender="owner@example.com", recipient="owner@example.com", subject="[pilot] test"):
    return {"labelIds": labels, "payload": {"mimeType": "multipart/mixed", "headers": [
        {"name": "From", "value": sender}, {"name": "To", "value": recipient}, {"name": "Subject", "value": subject},
    ], "parts": [{"filename": "jobs.json", "mimeType": "application/json", "body": {"attachmentId": "att", "size": 2}}]}}


@pytest.mark.parametrize("overrides", [
    {"labels": ["INBOX"]}, {"labels": ["SENT", "TRASH"]}, {"sender": "stranger@example.com"},
    {"recipient": "other@example.com"}, {"subject": "Re: [pilot] test"},
])
def test_gmail_rejects_before_attachment_download(overrides):
    source, messages = fake_gmail()
    messages.get().execute.return_value = msg(**overrides)
    assert source.attachments("a") is None
    messages.attachments.assert_not_called()


def test_gmail_paginated_discovery_and_attachment_decode():
    source, messages = fake_gmail()
    messages.list().execute.side_effect = [{"messages": [{"id": "a"}], "nextPageToken": "p"}, {"messages": [{"id": "b"}]}]
    assert source.candidates() == ["a", "b"]
    assert messages.list.call_args.kwargs["pageToken"] == "p"
    assert messages.list.call_args.kwargs["labelIds"] == ["SENT"]
    messages.get().execute.return_value = msg()
    messages.attachments().get().execute.return_value = {"data": "e30"}
    assert source.attachments("a") == [Attachment("jobs.json", b"{}")]
    messages.attachments().get().execute.return_value = {"data": "!!"}
    with pytest.raises(BadCommand):
        source.attachments("a")


def test_gmail_search_returns_bounded_plain_text_and_attachment_metadata():
    import base64

    source, messages = fake_gmail()
    messages.list().execute.return_value = {"messages": [{"id": "message_1"}], "nextPageToken": "next"}
    plain = base64.urlsafe_b64encode(b"Hello <script>not HTML</script>").decode().rstrip("=")
    rich = base64.urlsafe_b64encode(b"<b>ignored</b>").decode().rstrip("=")
    messages.get().execute.return_value = {
        "id": "message_1",
        "payload": {
            "mimeType": "multipart/alternative",
            "headers": [{"name": "Subject", "value": "A message"}],
            "parts": [
                {"mimeType": "text/plain", "body": {"data": plain}},
                {"mimeType": "text/html", "body": {"data": rich}},
                {"mimeType": "application/pdf", "filename": "report.pdf",
                 "body": {"attachmentId": "private-data", "size": 42}},
            ],
        },
    }

    result = source.search_messages("in:inbox", limit=3, page_token="previous")

    assert result["messages"][0]["body_text"] == "Hello <script>not HTML</script>"
    assert result["messages"][0]["attachments"] == [
        {"filename": "report.pdf", "mime_type": "application/pdf", "size": 42},
    ]
    assert result["next_page_token"] == "next"
    assert messages.list.call_args.kwargs["pageToken"] == "previous"
    messages.attachments.assert_not_called()


@pytest.mark.parametrize(("query", "limit", "token"), [
    ("x" * 301, 20, None), ("hello\nworld", 20, None), ("hello", 0, None), ("hello", 51, None),
    ("hello", 20, "bad\npage"),
])
def test_gmail_search_rejects_unsafe_limits(query, limit, token):
    source, messages = fake_gmail()
    with pytest.raises(ValueError):
        source.search_messages(query, limit=limit, page_token=token)
    messages.list.assert_not_called()


def test_gmail_message_rejects_invalid_id_before_api_call():
    source, messages = fake_gmail()
    with pytest.raises(ValueError, match="Invalid Gmail message ID"):
        source.message_summary("../other-user")
    messages.get.assert_not_called()


def test_gmail_message_text_is_bounded_before_decoding():
    import base64

    source, messages = fake_gmail()
    body = base64.urlsafe_b64encode(b"x" * 100_000).decode()
    messages.get().execute.return_value = {
        "id": "message_1",
        "payload": {"mimeType": "text/plain", "body": {"data": body}},
    }

    assert len(source.message_summary("message_1")["body_text"]) == 6000


def test_gmail_recipient_and_scopes(tmp_path):
    import base64
    import email

    cfg = Settings(tmp_path)
    assert len(scopes(cfg)) == 1 and len(scopes(replace(cfg, reply=True))) == 2
    source, messages = fake_gmail()
    source.report("Accepted", "abcd")
    raw = messages.send.call_args.kwargs["body"]["raw"]
    sent = email.message_from_bytes(base64.urlsafe_b64decode(raw))
    assert sent["To"] == source.owner and sent["From"] == source.owner
    assert "[pilot]" not in sent["Subject"].lower()


async def test_browser_adapter_waits_until_matching_session():
    from unittest.mock import AsyncMock

    service = MagicMock()
    service.call = AsyncMock(side_effect=[
        {"extension_connected": True}, {"youtube": {"logged_in": True, "detail": f"channel_id={TARGET}; ok"}},
        [{"ok": True, "status": "published"}], {"extension_connected": False},
    ])
    adapter = BrowserPublisher(service)
    assert await adapter.ready("youtube", TARGET)
    assert (await adapter.post(JOB))["status"] == "published"
    assert not await adapter.ready("youtube", TARGET)


def test_live_cutover_skips_old_messages(tmp_path):
    source, messages = fake_gmail()
    source.live_after_ms = 1000
    messages.get().execute.return_value = {**msg(), "internalDate": "999"}
    assert source.attachments("old") is None
    messages.attachments.assert_not_called()
