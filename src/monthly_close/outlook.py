from __future__ import annotations

from dataclasses import dataclass


class OutlookError(RuntimeError):
    """The mailbox did not answer as expected; the run stops instead of guessing."""


class MalformedNotice(OutlookError):
    """One notice whose own content cannot be read; the mailbox answered as expected.

    A scan queues it for review and goes on: anyone who can send a message would
    otherwise stop every run until it is deleted.
    """


# Shown for a notice listed without a readable subject; its source fails the same check.
UNREADABLE_SUBJECT = "(Asunto ausente o no válido)"

# Why a statement attachment is left out before it is opened.
STATEMENT_SIZE = "El adjunto está vacío o es demasiado grande."


@dataclass(frozen=True)
class Candidate:
    """A listed notice from an approved sender, before its source is read."""

    item_id: str
    sender: str
    subject: str


@dataclass(frozen=True)
class StatementFile:
    """A statement attachment of an approved sender, in memory only.

    content is None when the attachment itself cannot be used; problem says why.
    """

    name: str
    content: bytes | None
    received: str
    verified: bool = True
    problem: str = ""
