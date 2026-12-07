"""Gmail access for the invoice organizer: the allow-listed HTTP client.

Filing a registered invoice moves its message, which needs the gmail.modify scope.
That scope would also allow trashing, sending or relabelling anything, so this client
enforces a narrower allow-list in code: GET requests under /gmail/v1/users/me/ and a
single write, POST /gmail/v1/users/me/messages/{id}/modify with exactly one existing
user label added and INBOX removed. Never delete, trash, send, mark as read or create labels.
"""
from __future__ import annotations

import base64
import binascii
import re
from html.parser import HTMLParser
from collections.abc import Generator, Iterator
from contextlib import contextmanager
from itertools import islice
from datetime import date, datetime, timezone
from email.message import Message
from email.utils import parseaddr
from pathlib import Path
from urllib.parse import quote, unquote, urlparse

from mail_invoices.documents import MAX_FILE_BYTES, TOO_LARGE
from mail_invoices.folders import FiledMessage
from mail_invoices.graph_mailbox import (
    BODY_LIMIT, CANDIDATE_SCAN_LIMIT, PAGE_SIZE, SUPPORTED_EXTENSIONS, InboxCandidate,
    InvoiceGraphClient, MailboxError, MailFolder, MessageDetail, has_dot_segments,
    is_invoice_candidate, received_since, safe_file_name,
)
from shared import gmail_auth
from shared.storage import data_root

GMAIL_ROOT = "https://gmail.googleapis.com/gmail/v1/users/me"
MODIFY_PATH = re.compile(r"/gmail/v1/users/me/messages/[A-Za-z0-9]+/modify")
USER_LABEL = re.compile(r"Label_\d+")
QUOTA_REASONS = {"rateLimitExceeded", "userRateLimitExceeded"}
NOT_ALLOWED = "Operación de Gmail no permitida: el agente solo lee y mueve correos."
EMPTY = "el archivo está vacío"


def gmail_token_path() -> Path:
    return data_root() / "MailInvoiceAgent" / "gmail_token.json"


def _is_move(payload: object) -> bool:
    if not isinstance(payload, dict) or set(payload) != {"addLabelIds", "removeLabelIds"}:
        return False
    added, removed = payload["addLabelIds"], payload["removeLabelIds"]
    return (
        isinstance(added, list) and len(added) == 1 and isinstance(added[0], str)
        and USER_LABEL.fullmatch(added[0]) is not None and removed == ["INBOX"]
    )


def validate_gmail_request(method: str, url: str, payload: dict | None) -> None:
    """Only reads under /gmail/v1/users/me/ and the single label move may leave this process."""
    parsed = urlparse(url)
    if (
        parsed.scheme != "https" or parsed.hostname != "gmail.googleapis.com"
        or parsed.port not in (None, 443) or parsed.username or parsed.password
        or not parsed.path.startswith("/gmail/v1/users/me/") or has_dot_segments(parsed.path)
        or "%2f" in parsed.path.lower() or parsed.fragment
    ):
        raise MailboxError(NOT_ALLOWED)
    if method == "GET":
        return
    if (
        method == "POST" and MODIFY_PATH.fullmatch(unquote(parsed.path)) and not parsed.query
        and "?" not in url and _is_move(payload)
    ):
        return
    raise MailboxError(NOT_ALLOWED)


class InvoiceGmailClient(InvoiceGraphClient):
    """Gmail client with bounded retries and the read-and-move allow-list."""

    service = "Gmail"
    short_name = "Gmail"
    headers: dict[str, str] = {}

    def validate(self, method: str, url: str, payload: dict | None) -> None:
        validate_gmail_request(method, url, payload)

    def _is_quota(self, response) -> bool:
        if response.status_code != 403:
            return False
        try:
            errors = response.json()["error"]["errors"]
            return any(item.get("reason") in QUOTA_REASONS for item in errors)
        except (ValueError, KeyError, TypeError, AttributeError):
            return False


# ------------------------------------------------------------------ session


def _translated(call, *args, **kwargs):
    """Run a shared Google call and raise this feature's own error with the same text."""
    try:
        return call(*args, **kwargs)
    except gmail_auth.GoogleAuthError as exc:
        raise MailboxError(str(exc)) from exc


def login(client_secrets: Path) -> str:
    """Sign in through the person's browser; the session is saved only for a verified account."""
    credentials = _translated(gmail_auth.sign_in, client_secrets, gmail_auth.MODIFY)
    client = InvoiceGmailClient(lambda: _translated(gmail_auth.access_token, credentials))
    try:
        address = client.get_json(f"{GMAIL_ROOT}/profile").get("emailAddress")
    finally:
        client.close()
    if not isinstance(address, str) or not address:
        raise MailboxError("Google no devolvió la cuenta de la sesión; no se guarda.")
    _translated(gmail_auth.save, credentials, gmail_token_path())
    return address


# ------------------------------------------------------------------ mailbox


def _part_header(part: dict, name: str) -> str:
    headers = part.get("headers")
    for item in headers if isinstance(headers, list) else []:
        if isinstance(item, dict) and str(item.get("name", "")).lower() == name.lower():
            return str(item.get("value", ""))
    return ""


def _header(message: dict, name: str) -> str:
    return _part_header(message.get("payload") or {}, name)


def _sender(message: dict) -> str:
    address = parseaddr(_header(message, "From"))[1]
    if not re.fullmatch(r"[^@\s]+@[^@\s]+", address):
        raise LookupError("Falta el remitente del correo o es ambiguo")
    return address


def _subject(message: dict) -> str:
    subject = _header(message, "Subject").strip()
    if not subject:
        raise LookupError("El asunto del correo está vacío")
    return subject


def _labels(message: dict) -> frozenset[str]:
    labels = message.get("labelIds", [])
    if not isinstance(labels, list) or not all(isinstance(label, str) for label in labels):
        raise MailboxError("Etiquetas del mensaje no reconocidas.")
    return frozenset(labels)


def _decode(data: object) -> bytes:
    if not isinstance(data, str):
        raise MailboxError("Contenido de Gmail no reconocido.")
    try:
        return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))
    except (binascii.Error, ValueError) as exc:
        raise MailboxError("Contenido de Gmail no reconocido.") from exc


def _parts(payload: dict) -> Iterator[dict]:
    yield payload
    for part in payload.get("parts") or []:
        if isinstance(part, dict):
            yield from _parts(part)


def _decoded_text(part: dict) -> str:
    """The part's text in the charset its Content-Type declares; UTF-8 when absent or unknown."""
    data = _decode(part["body"]["data"])
    declared = Message()
    declared["Content-Type"] = _part_header(part, "Content-Type")
    charset = declared.get_content_charset()
    if charset:
        try:
            return data.decode(charset, "replace")
        except LookupError:
            pass
    return data.decode("utf-8", "replace")


class _HtmlText(HTMLParser):
    """The visible text of an HTML body: no tags, styles or scripts, with entities decoded."""

    HIDDEN = {"style", "script", "head", "title"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._hidden = 0

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag in self.HIDDEN:
            self._hidden += 1

    def handle_endtag(self, tag: str) -> None:
        if tag in self.HIDDEN and self._hidden:
            self._hidden -= 1

    def handle_data(self, data: str) -> None:
        if not self._hidden:
            self.parts.append(data)


def _html_text(html: str) -> str:
    parser = _HtmlText()
    parser.feed(html)
    parser.close()
    return " ".join(" ".join(parser.parts).split())


def _text_body(payload: dict) -> str:
    """The plain-text part, or the HTML part without tags when there is none."""
    found = {}
    for part in _parts(payload):
        data = (part.get("body") or {}).get("data")
        if data and not part.get("filename") and part.get("mimeType") in ("text/plain", "text/html"):
            found.setdefault(part["mimeType"], part)
    if "text/plain" in found:
        return _decoded_text(found["text/plain"])
    if "text/html" in found:
        return _html_text(_decoded_text(found["text/html"]))
    return ""  # an e-mail that only carries attachments has no body, as with Graph


class GmailMailbox:
    """The invoice mailbox over Gmail: user labels play the role of folders."""

    def __init__(self, client: InvoiceGmailClient) -> None:
        self.client = client
        self._folders: list[MailFolder] | None = None

    def _listed(self, params: dict) -> Iterator[dict]:
        token = None
        while True:
            data = self.client.get_json(f"{GMAIL_ROOT}/messages", {**params, **({"pageToken": token} if token else {})})
            values = data.get("messages", [])
            if not isinstance(values, list) or not all(isinstance(item, dict) for item in values):
                raise MailboxError("Respuesta de lista no reconocida.")
            yield from values
            token = data.get("nextPageToken")
            if not token:
                return
            if not isinstance(token, str):
                raise MailboxError("Enlace de página no reconocido.")

    def _metadata(self, identifier: object) -> dict:
        if not isinstance(identifier, str) or not identifier:
            raise MailboxError("Falta identificador de mensaje en la lista.")
        raw = self.client.get_json(
            f"{GMAIL_ROOT}/messages/{quote(identifier, safe='')}",
            {"format": "metadata", "metadataHeaders": ["From", "Subject"]},
        )
        if raw.get("id") != identifier:
            raise LookupError("Gmail devolvió otro correo")
        return raw

    def folders(self) -> list[MailFolder]:
        """Every existing user label by its full name; never creates or changes labels."""
        if self._folders is not None:
            return self._folders
        labels = self.client.get_json(f"{GMAIL_ROOT}/labels").get("labels")
        if not isinstance(labels, list):
            raise MailboxError("Respuesta de etiquetas no reconocida.")
        found = []
        for raw in labels:
            if not isinstance(raw, dict) or raw.get("type") != "user":
                continue
            identifier, name = raw.get("id"), raw.get("name")
            if not isinstance(identifier, str) or not isinstance(name, str) or not name.strip():
                raise LookupError("Etiqueta de Gmail sin nombre reconocible")
            found.append(MailFolder(name.strip(), name.strip().rsplit("/", 1)[-1], identifier))
        paths = [folder.path for folder in found]
        if len(paths) != len(set(paths)):
            raise LookupError("Las etiquetas del buzón son ambiguas")
        self._folders = sorted(found, key=lambda folder: folder.path.casefold())
        return self._folders

    def folder(self, path: str) -> MailFolder:
        matches = [folder for folder in self.folders() if folder.path == path]
        if len(matches) != 1:
            raise LookupError(f"La carpeta de destino no existe o es ambigua: {path}")
        return matches[0]

    def holds(self, detail: MessageDetail, folder: MailFolder) -> bool:
        return folder.id in detail.label_ids and "INBOX" not in detail.label_ids

    def inbox_id(self) -> str:
        return "INBOX"

    def candidates(self, days: int, today: date) -> list[InboxCandidate]:
        """Inbox messages with attachments that look like invoices; opens none of them."""
        # The same range as Graph: after: takes seconds since the epoch.
        since = int(received_since(days, today).timestamp())
        listing = {"labelIds": "INBOX", "q": f"after:{since} has:attachment", "maxResults": PAGE_SIZE}
        found = []
        for examined, entry in enumerate(self._listed(listing), start=1):
            if examined > CANDIDATE_SCAN_LIMIT:
                raise MailboxError("Demasiados correos con adjuntos en el rango; reduce --days.")
            raw = self._metadata(entry.get("id"))
            try:
                sender, subject = _sender(raw), _subject(raw)
            except LookupError:
                continue  # without sender or subject it cannot be an invoice to file
            try:
                received = datetime.fromtimestamp(int(raw["internalDate"]) / 1000, timezone.utc)
            except (KeyError, TypeError, ValueError, OverflowError, OSError) as exc:
                raise MailboxError("Fecha de recepción no reconocida en Gmail.") from exc
            candidate = InboxCandidate(
                raw["id"], sender, subject, received, str(raw.get("snippet") or "")[:300],
                "UNREAD" in _labels(raw),
            )
            if is_invoice_candidate(candidate):
                found.append(candidate)
        return found

    def message(self, identifier: str) -> MessageDetail:
        raw = self.client.get_json(f"{GMAIL_ROOT}/messages/{quote(identifier, safe='')}", {"format": "full"})
        if raw.get("id") != identifier:
            raise LookupError("Gmail devolvió otro correo")
        labels = _labels(raw)
        body = _text_body(raw.get("payload") or {})
        return MessageDetail(identifier, _sender(raw), _subject(raw), body[:BODY_LIMIT], "", labels)

    def folder_of(self, identifier: str) -> str | None:
        """INBOX, OTRA for any other place, or None when the message no longer exists."""
        try:
            raw = self.client.get_json(
                f"{GMAIL_ROOT}/messages/{quote(identifier, safe='')}", {"format": "minimal"},
            )
        except MailboxError as error:
            if error.status == 404:
                return None
            raise
        if raw.get("id") != identifier:
            raise LookupError("Gmail devolvió otro correo")
        return "INBOX" if "INBOX" in _labels(raw) else "OTRA"

    def download_attachments(self, identifier: str, target_dir: Path) -> tuple[list[Path], list[str]]:
        """Save the message's PDF, XML and ZIP files."""
        target_dir.mkdir(parents=True, exist_ok=True)
        base = f"{GMAIL_ROOT}/messages/{quote(identifier, safe='')}"
        raw = self.client.get_json(base, {"format": "full"})
        if raw.get("id") != identifier:
            raise LookupError("Gmail devolvió otro correo")
        saved, errors, taken = [], [], set()
        for part in _parts(raw.get("payload") or {}):
            name, body = part.get("filename"), part.get("body") or {}
            if not isinstance(name, str) or not name or Path(name).suffix.lower() not in SUPPORTED_EXTENSIONS:
                continue
            attachment, inline, size = body.get("attachmentId"), body.get("data"), body.get("size")
            if size == 0 and type(size) is int:
                errors.append(f"{Path(name).name}: {EMPTY}")  # Gmail sends no data for an empty file
                continue
            if type(size) is not int or not isinstance(attachment, str) and not isinstance(inline, str):
                raise MailboxError("Adjunto sin identificador o tamaño reconocibles.")
            if size > 2 * MAX_FILE_BYTES:
                errors.append(f"{Path(name).name}: {TOO_LARGE}")
                continue
            if isinstance(attachment, str):
                inline = self.client.get_json(f"{base}/attachments/{quote(attachment, safe='')}").get("data")
            data = _decode(inline)
            if len(data) > MAX_FILE_BYTES:
                errors.append(f"{Path(name).name}: {TOO_LARGE}")
                continue
            path = target_dir / safe_file_name(name, taken)
            path.write_bytes(data)
            saved.append(path)
        return saved, errors

    def history(self, authorized: list[str], limit: int = 5) -> list[FiledMessage]:
        """Sender and subject of the latest messages in explicitly authorized labels."""
        history = []
        for path in authorized:
            folder = self.folder(path)
            for entry in islice(self._listed({"labelIds": folder.id, "maxResults": limit}), limit):
                raw = self._metadata(entry.get("id"))
                history.append(FiledMessage(_sender(raw), _subject(raw), path))
        return history

    def move(self, identifier: str, folder: MailFolder) -> str:
        moved = self.client.post_json(
            f"{GMAIL_ROOT}/messages/{quote(identifier, safe='')}/modify",
            {"addLabelIds": [folder.id], "removeLabelIds": ["INBOX"]},
        )
        if not isinstance(moved.get("id"), str):
            raise MailboxError("Gmail no confirmó el mensaje movido.")
        return moved["id"]


@contextmanager
def open_gmail_mailbox(settings) -> Generator[GmailMailbox]:
    """Mailbox over the saved invoice session; the HTTP client is always closed."""
    token = _translated(gmail_auth.silent_token, gmail_token_path(), gmail_auth.MODIFY)
    client = InvoiceGmailClient(lambda: _translated(token))
    try:
        yield GmailMailbox(client)
    finally:
        client.close()
