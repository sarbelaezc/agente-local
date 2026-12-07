"""The invoice mailbox of the configured provider: what the batch needs, and how to open it."""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from typing import Protocol

from mail_invoices.folders import FiledMessage
from mail_invoices.graph_mailbox import InboxCandidate, MailFolder, MessageDetail
from mail_invoices.settings import MailSettings


class InvoiceMailbox(Protocol):
    """Read candidates, download attachments and move approved messages; nothing else."""

    def folders(self) -> list[MailFolder]: ...
    def folder(self, path: str) -> MailFolder: ...
    def candidates(self, days: int, today: date) -> list[InboxCandidate]: ...
    def message(self, identifier: str) -> MessageDetail: ...
    def inbox_id(self) -> str: ...
    def folder_of(self, identifier: str) -> str | None: ...
    def download_attachments(self, identifier: str, target_dir: Path) -> tuple[list[Path], list[str]]: ...
    def history(self, authorized: list[str], limit: int = 5) -> list[FiledMessage]: ...
    def move(self, identifier: str, folder: MailFolder) -> str: ...
    def holds(self, detail: MessageDetail, folder: MailFolder) -> bool: ...


@contextmanager
def open_mailbox(settings: MailSettings) -> Iterator[InvoiceMailbox]:
    """Mailbox over the saved session of the configured provider; always closed."""
    from mail_invoices import gmail_mailbox, graph_mailbox

    opener = gmail_mailbox.open_gmail_mailbox if settings.provider == "gmail" else graph_mailbox.open_mailbox
    with opener(settings) as mailbox:
        yield mailbox


def login(settings: MailSettings) -> str:
    """Sign in to the invoice mailbox in the system browser and return the account."""
    from mail_invoices import gmail_mailbox, graph_mailbox

    if settings.provider == "gmail":
        return gmail_mailbox.login(settings.gmail_client_secrets)
    return graph_mailbox.interactive_login(
        settings.graph_client_id, settings.graph_authority, graph_mailbox.token_cache_path(),
    )
