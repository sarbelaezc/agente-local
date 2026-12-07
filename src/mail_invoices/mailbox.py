"""The invoice mailbox of any provider: its model, what the batch needs from it, how to open it,
and the batch operations (verify, move) that work the same over Graph and Gmail."""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, time as day_time, timedelta, timezone
from hashlib import sha256
from pathlib import Path
from typing import Protocol

from mail_invoices.folders import FiledMessage
from mail_invoices.settings import MailSettings

BODY_LIMIT = 6000
PAGE_SIZE = 100
CANDIDATE_SCAN_LIMIT = 500
INVOICE_TERMS = ("factura", "invoice", "recibo", "cfdi", "comprobante", "documento electronico")
SUPPORTED_EXTENSIONS = {".pdf", ".xml", ".zip"}


class MailboxError(RuntimeError):
    """The mailbox (Microsoft Graph or Gmail) did not answer as expected; the batch stops instead of guessing."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class MessageChanged(LookupError):
    """The message is no longer the one a person reviewed; it needs a new approval."""


@dataclass(frozen=True)
class MailFolder:
    path: str
    name: str
    id: str


@dataclass(frozen=True)
class InboxCandidate:
    id: str
    sender: str
    subject: str
    received: datetime
    preview: str
    unread: bool

    @property
    def text(self) -> str:
        """What a person sees in the list: sender, subject and preview."""
        return f"{self.sender}\n{self.subject}\n{self.preview}"


@dataclass(frozen=True)
class MessageDetail:
    id: str
    sender: str
    subject: str
    body: str
    folder_id: str
    label_ids: frozenset[str] = frozenset()

    @property
    def body_digest(self) -> str:
        return sha256(self.body.encode("utf-8")).hexdigest()


def _plain(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch)).lower()


def is_invoice_candidate(candidate: InboxCandidate) -> bool:
    text = _plain(candidate.text)
    return any(term in text for term in INVOICE_TERMS)


def filter_candidates(candidates: list[InboxCandidate], text: str) -> list[InboxCandidate]:
    query = _plain(text.strip())
    if not query:
        raise ValueError("El filtro de texto de candidatos no puede estar vacío")
    return [candidate for candidate in candidates if query in _plain(candidate.text)]


def safe_file_name(name: str, taken: set[str]) -> str:
    """Attachment name without folders or reserved characters, unique in its directory."""
    base = Path(name.replace("\\", "/")).name
    base = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", base).strip(" .") or "adjunto"
    stem, suffix = Path(base).stem[:120] or "adjunto", Path(base).suffix.lower()
    candidate, counter = f"{stem}{suffix}", 2
    while candidate.casefold() in taken:
        candidate = f"{stem} ({counter}){suffix}"
        counter += 1
    taken.add(candidate.casefold())
    return candidate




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


# ------------------------------------------------------------------ batch operations


def discover_folders(mailbox: InvoiceMailbox) -> list[MailFolder]:
    return mailbox.folders()


def scan_candidates(mailbox: InvoiceMailbox, days: int, today: date) -> list[InboxCandidate]:
    return mailbox.candidates(days, today)


def received_since(days: int, today: date) -> datetime:
    """Start of the --days range: midnight UTC of `days` days before `today`, for every provider."""
    return datetime.combine(today - timedelta(days=days), day_time.min, timezone.utc)


def read_history(mailbox: InvoiceMailbox | None, authorized: list[str], limit: int = 5) -> list[FiledMessage]:
    """The mailbox's history of each authorized folder, at most five messages per folder."""
    if not 1 <= limit <= 5:
        raise ValueError("El límite del historial debe estar entre 1 y 5")
    if not authorized:
        return []
    assert mailbox is not None
    return mailbox.history(authorized, limit)


def _same_identity(detail: MessageDetail, message: dict) -> bool:
    return (detail.sender, detail.subject) == (message["sender"], message["subject"])


def verify_destination(mailbox: InvoiceMailbox, message: dict, folder: str) -> None:
    """The approved message is in the approved folder, with the reviewed sender and subject."""
    destination = mailbox.folder(folder)
    detail = mailbox.message(message["conversation"])
    if not mailbox.holds(detail, destination):
        raise LookupError("No se pudo verificar el destino; revisa el buzón a mano")
    if not _same_identity(detail, message):
        raise LookupError("Los datos del correo en el destino no coinciden; revisa el buzón a mano")


def verify_unchanged(mailbox: InvoiceMailbox, message: dict) -> MessageDetail:
    """The message as it is now, only if it is still the reviewed one."""
    detail = mailbox.message(message["conversation"])
    if not _same_identity(detail, message):
        raise MessageChanged("Los datos de la conversación cambiaron; movimiento bloqueado")
    if message.get("body_digest") and detail.body_digest != message["body_digest"]:
        raise MessageChanged("El cuerpo del correo cambió después de revisarlo; movimiento bloqueado")
    return detail


def move_registered_message(
    mailbox: InvoiceMailbox, message: dict, folder: str, *, approved: bool,
    before_move: Callable[[], None] | None = None,
) -> None:
    """Move one approved, registered message after checking it is still the reviewed one."""
    if not approved or not message["eligible"]:
        raise ValueError("Mover el correo requiere el registro verificado y una aprobación explícita")
    destination = mailbox.folder(folder)
    detail = verify_unchanged(mailbox, message)
    # No retries after this side effect: a verification failure requires manual review.
    if before_move is not None:
        before_move()
    message["movement_attempted"] = True
    message["movement_status"] = "unverified"
    moved_id = mailbox.move(detail.id, destination)
    if moved_id != detail.id:
        raise LookupError("El buzón cambió la identidad del correo al moverlo; revisa el buzón a mano")
    verify_destination(mailbox, message, folder)
    message["movement_status"] = "verified"
