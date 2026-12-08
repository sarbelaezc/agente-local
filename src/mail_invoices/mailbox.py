"""The invoice mailbox of any provider: its model, what the batch needs from it, how to open it,
and the batch operations (verify, move) that work the same over Graph and Gmail."""
from __future__ import annotations

import re
import time
import unicodedata
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, time as day_time, timedelta, timezone
from hashlib import sha256
from pathlib import Path
from typing import Protocol

import httpx

from mail_invoices.folders import FiledMessage
from mail_invoices.settings import MailSettings
from shared.mail_api import error_fields, retry_after

BODY_LIMIT = 6000
PAGE_SIZE = 100
CANDIDATE_SCAN_LIMIT = 500
INVOICE_TERMS = ("factura", "invoice", "recibo", "cfdi", "comprobante", "documento electronico")
SUPPORTED_EXTENSIONS = {".pdf", ".xml", ".zip"}
# Throttling and transient gateway failures; a read is safe to repeat.
RETRYABLE = {429, 500, 502, 503, 504}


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




class MailboxApiClient:
    """HTTP client of a mailbox API with bounded retries; each provider sets its allow-list.

    Subclasses set ``service``, ``short_name`` and ``headers`` and implement ``validate``,
    which must refuse every request that is not a read or the single allowed move.
    """

    service = ""
    short_name = ""
    headers: dict[str, str] = {}

    def __init__(
        self, token: Callable[[], str], http: httpx.Client | None = None,
        sleep: Callable[[float], None] = time.sleep, retries: int = 3,
    ) -> None:
        self._token = token
        self._http = http or httpx.Client(timeout=30, follow_redirects=False)
        self._sleep = sleep
        self._retries = retries

    def close(self) -> None:
        self._http.close()

    def validate(self, method: str, url: str, payload: dict | None) -> None:
        raise NotImplementedError

    def _wait(self, method: str, response, attempt: int) -> float | None:
        """Seconds to wait before repeating, or None when the answer is final.

        Throttling (429) rejects the request before acting, so even a move may wait.
        """
        retryable = response.status_code in RETRYABLE if method == "GET" else response.status_code == 429
        return retry_after(response) if retryable else None

    def _send(self, method: str, url: str, params: dict | None = None, payload: dict | None = None):
        self.validate(method, url, payload)
        for attempt in range(self._retries + 1):
            headers = {"Authorization": "Bearer " + self._token(), **self.headers}
            try:
                if method == "GET":
                    response = self._http.get(url, params=params, headers=headers)
                else:
                    response = self._http.post(url, json=payload, headers=headers)
            except httpx.HTTPError as exc:
                # A read is safe to repeat; a move whose answer was lost is verified instead.
                if method == "GET" and attempt < self._retries:
                    self._sleep(5.0 * (attempt + 1))
                    continue
                raise MailboxError(f"No se pudo contactar con {self.service}.") from exc
            wait = self._wait(method, response, attempt)
            if wait is not None and attempt < self._retries:
                self._sleep(wait)
                continue
            if response.status_code not in (200, 201):
                code, text = error_fields(response)
                raise MailboxError(
                    f"{self.short_name} respondió {response.status_code}" + (f" ({code}: {text[:200]})" if code or text else "."),
                    status=response.status_code,
                )
            return response
        raise MailboxError(f"La cantidad de reintentos de {self.short_name} no puede ser negativa.")

    def get_json(self, url: str, params: dict | None = None) -> dict:
        return self._json(self._send("GET", url, params))

    def get_bytes(self, url: str) -> bytes:
        return self._send("GET", url).content

    def post_json(self, url: str, payload: dict) -> dict:
        return self._json(self._send("POST", url, payload=payload))

    def _json(self, response) -> dict:
        try:
            data = response.json()
        except ValueError as exc:
            raise MailboxError(f"{self.short_name} devolvió una respuesta que no es JSON.") from exc
        if not isinstance(data, dict):
            raise MailboxError(f"{self.short_name} devolvió una respuesta JSON inesperada.")
        return data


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
