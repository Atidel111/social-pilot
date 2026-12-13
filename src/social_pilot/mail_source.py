"""Read-only command source; a status notifier is a separate opt-in."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


class BadCommand(ValueError):
    """A command was found, but is outside the input contract."""


@dataclass(frozen=True)
class Attachment:
    filename: str
    data: bytes


class MailSource(Protocol):
    def candidates(self) -> list[str]: ...
    def attachments(self, message_id: str) -> list[Attachment] | None: ...
    def report(self, status: str, reference: str) -> None: ...
