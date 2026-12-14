import imaplib
import json
import os
from unittest.mock import MagicMock, Mock

import pytest

from social_pilot.config import Settings
from social_pilot.gmail_imap import ALL_MAIL, GmailSource, save_credentials


def test_gmail_source_uses_imap_ssl_with_owner_and_local_app_password(tmp_path, monkeypatch):
    cfg = Settings(tmp_path, owner="owner@example.com")
    (tmp_path / "gmail-imap.json").write_text(
        json.dumps({"email": cfg.owner, "app_password": "app-password"}), encoding="utf-8",
    )
    connection = Mock()
    connection.select.return_value = ("OK", [b"0"])
    imap_factory = Mock(return_value=connection)
    monkeypatch.setattr("social_pilot.gmail_imap.imaplib.IMAP4_SSL", imap_factory)

    with GmailSource(cfg) as source:
        assert source.profile()["email"] == cfg.owner

    imap_factory.assert_called_once()
    connection.login.assert_called_once_with(cfg.owner, "app-password")
    connection.select.assert_any_call(ALL_MAIL, readonly=True)
    assert connection.select.call_count == 2
    connection.logout.assert_called_once()


def test_save_credentials_validates_before_replacing_local_file(tmp_path, monkeypatch):
    cfg = Settings(tmp_path, owner="owner@example.com")
    (tmp_path / "gmail-imap.json").write_text('{"app_password":"old"}', encoding="utf-8")
    source = MagicMock()
    monkeypatch.setattr("social_pilot.gmail_imap.GmailSource", Mock(return_value=source))

    save_credentials(cfg, "new-app-password")

    saved = json.loads((tmp_path / "gmail-imap.json").read_text(encoding="utf-8"))
    assert saved == {"email": cfg.owner, "app_password": "new-app-password"}
    if os.name == "posix":
        assert (tmp_path / "gmail-imap.json").stat().st_mode & 0o777 == 0o600


def test_rejected_password_does_not_replace_saved_connection(tmp_path, monkeypatch):
    cfg = Settings(tmp_path, owner="owner@example.com")
    path = tmp_path / "gmail-imap.json"
    path.write_text('{"app_password":"old"}', encoding="utf-8")

    class RejectLogin:
        def __init__(self, *_args, **_kwargs):
            raise imaplib.IMAP4.error("authentication failed")

    monkeypatch.setattr("social_pilot.gmail_imap.GmailSource", RejectLogin)
    with pytest.raises(imaplib.IMAP4.error):
        save_credentials(cfg, "wrong-password")
    assert json.loads(path.read_text(encoding="utf-8"))["app_password"] == "old"


def test_oversized_message_is_rejected_before_body_fetch():
    source = object.__new__(GmailSource)
    source.imap = Mock()
    source.imap.uid.return_value = ("OK", [b"1 (UID 4 RFC822.SIZE 5000)"])

    with pytest.raises(ValueError, match="size limit"):
        source._fetch("4", "(UID RFC822.SIZE BODY.PEEK[])", max_bytes=1024)
    source.imap.uid.assert_called_once_with("FETCH", "4", "(UID RFC822.SIZE)")


def test_large_search_is_rejected_instead_of_silently_truncated():
    source = object.__new__(GmailSource)
    source.imap = Mock()
    source.imap.uid.return_value = ("OK", [b" ".join(str(uid).encode() for uid in range(5001))])

    with pytest.raises(ValueError, match="narrow the search"):
        source._search("in:anywhere")


def test_optional_receipt_uses_self_recipient_over_gmail_smtp(monkeypatch):
    source = object.__new__(GmailSource)
    source.owner = "owner@example.com"
    source.reply = True
    source._password = "app-password"
    smtp = MagicMock()
    session = MagicMock()
    session.__enter__.return_value = smtp
    smtp_factory = Mock(return_value=session)
    monkeypatch.setattr("social_pilot.gmail_imap.smtplib.SMTP_SSL", smtp_factory)

    source.report("Accepted", "abcd")

    assert smtp_factory.call_args.args[:2] == ("smtp.gmail.com", 465)
    smtp.login.assert_called_once_with(source.owner, "app-password")
    receipt = smtp.send_message.call_args.args[0]
    assert receipt["To"] == source.owner
    assert receipt["From"] == source.owner
