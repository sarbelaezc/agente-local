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


@dataclass(frozen=True)
class Candidate:
    """A listed notice from an approved sender, before its source is read."""

    item_id: str
    sender: str
    subject: str
