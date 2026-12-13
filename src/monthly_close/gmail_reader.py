from __future__ import annotations

from datetime import datetime, timedelta, timezone
from email.utils import getaddresses
from itertools import islice
from typing import Callable, Iterator
from urllib.parse import quote

from monthly_close.domain import EMAIL, clean_text
from monthly_close.extraction import Mail
from monthly_close.gmail_client import GMAIL_ROOT, GmailClient, GmailError
from monthly_close.outlook import (
    LIMIT_REACHED, STATEMENT_SIZE, UNREADABLE_SUBJECT, Candidate, MalformedNotice, OutlookError, StatementFile,
)
from monthly_close.source_reader import checkpoint_key, parse_source, sender_verified
from shared.mail_api import gmail_decode, gmail_parts

DEFAULT_ORIGIN = "mail.google.com"
FOLDER = ("Gmail",)
HISTORY_KEY = "history"
PAGE_SIZE = 500
# Most recent messages of the approved senders the pilot looks at, as in the Outlook reader.
PILOT_WINDOW = 50
# Messages the person wrote are never notices from a bank.
OWN_LABELS = {"SENT", "DRAFT"}
# Gmail search dates are coarse; list one extra day and cut exactly on the received time.
QUERY_MARGIN = timedelta(days=1)
# Part names and sizes only, three levels deep: no message text is downloaded.
# shortcut: an attachment nested deeper is not seen; add a level if a bank nests more.
_PART = "filename,body(attachmentId,size)"
PARTS_FIELDS = f"id,internalDate,payload(headers,{_PART},parts({_PART},parts({_PART},parts({_PART}))))"


# Gmail gives a part's data inline instead of an attachment id; the text of a mail is never requested.
INLINE_STATEMENT = "El adjunto viene dentro del correo y no como archivo."


def _received(message: dict) -> datetime:
    value = message.get("internalDate")
    if value is None:
        raise OutlookError("Fecha de recepcion no reconocida en Gmail.")
    try:
        millis = int(value)
    except (TypeError, ValueError) as exc:
        raise OutlookError("Fecha de recepcion no reconocida en Gmail.") from exc
    return datetime.fromtimestamp(millis / 1000, timezone.utc)


def _header(message: dict, name: str) -> str | None:
    headers = (message.get("payload") or {}).get("headers")
    if not isinstance(headers, list):
        raise GmailError("Encabezados de Gmail no reconocidos.")
    values = [
        item.get("value") for item in headers
        if isinstance(item, dict) and str(item.get("name", "")).lower() == name.lower()
    ]
    if len(values) != 1 or not isinstance(values[0], str):
        return None
    return values[0]


class GmailSourceReader:
    """Read authorized notices from Gmail with the read-only gmail.readonly scope.

    Messages are listed by exact approved senders (spam and trash included), checked
    against their headers, and their raw MIME goes through the same parse_source checks
    as Outlook. Only the message text is decoded; attachments are never read.
    """

    def __init__(self, client: GmailClient, approved_senders: list[str], origin: str = DEFAULT_ORIGIN) -> None:
        if not approved_senders or any(
            not EMAIL.fullmatch(sender) or any(char in sender for char in "\"(){}") for sender in approved_senders
        ):
            raise ValueError("El lector de Gmail requiere remitentes exactos aprobados.")
        self.client = client
        self.origin = origin
        self.approved_senders = [sender.lower() for sender in approved_senders]
        self.active_folder: tuple[str, ...] | None = FOLDER
        self._received: dict[str, str] = {}
        self.pilot_window = PILOT_WINDOW
        # Told (checked, total) while message metadata is read, before any notice is visited.
        self.on_listed: Callable[[int, int], None] | None = None

    def _query(self, since: datetime | None) -> str:
        senders = " OR ".join(f'"{sender}"' for sender in self.approved_senders)
        query = f"from:({senders})"
        if since is not None:
            query += f" after:{int((since - QUERY_MARGIN).timestamp())}"
        return query

    def _ids(self, query: str, page_size: int = PAGE_SIZE) -> Iterator[str]:
        token: str | None = None
        while True:
            params: dict = {"q": query, "includeSpamTrash": "true", "maxResults": page_size}
            if token:
                params["pageToken"] = token
            data = self.client.get_json(f"{GMAIL_ROOT}/messages", params)
            messages = data.get("messages", [])
            if not isinstance(messages, list):
                raise GmailError("Respuesta de lista de Gmail no reconocida.")
            for item in messages:
                identifier = item.get("id") if isinstance(item, dict) else None
                if not isinstance(identifier, str) or not identifier:
                    raise OutlookError("Falta identificador de mensaje en la lista de Gmail.")
                yield identifier
            token = data.get("nextPageToken")
            if token is None:
                return
            if not isinstance(token, str):
                raise GmailError("Enlace de pagina de Gmail no reconocido.")

    def _metadata(self, identifier: str) -> dict | None:
        """List metadata of one message; None when it was deleted after being listed."""
        try:
            message = self.client.get_json(
                f"{GMAIL_ROOT}/messages/{quote(identifier, safe='')}",
                {"format": "metadata", "metadataHeaders": ["From", "Subject"]},
            )
        except GmailError as exc:
            if exc.status == 404:
                return None
            raise
        if message.get("id") != identifier:
            raise GmailError("Gmail devolvio otro mensaje al pedir sus metadatos.")
        return message

    def _authorized(self, message: dict) -> Candidate | None:
        """Candidate for an exact approved sender; unrelated messages are never opened."""
        labels = message.get("labelIds", [])
        if not isinstance(labels, list) or OWN_LABELS & set(labels):
            return None
        sender = _header(message, "From")
        addresses = getaddresses([sender]) if sender else []
        address = addresses[0][1].strip().lower() if len(addresses) == 1 else ""
        if not EMAIL.fullmatch(address) or address not in self.approved_senders:
            return None
        try:
            subject = clean_text(_header(message, "Subject"), 300)
        except ValueError:
            subject = UNREADABLE_SUBJECT  # reading its source fails, and the scan queues it
        self._received[message["id"]] = _received(message).isoformat()
        return Candidate(message["id"], address, subject)

    def _candidates(self, identifiers: list[str], since: datetime | None) -> list[tuple[datetime, dict]]:
        found: list[tuple[datetime, dict]] = []
        unique = list(dict.fromkeys(identifiers))
        for checked, identifier in enumerate(unique, 1):
            if self.on_listed is not None:
                self.on_listed(checked, len(unique))
            message = self._metadata(identifier)
            if message is None:
                continue
            stamp = _received(message)
            if since is None or stamp >= since:
                found.append((stamp, message))
        return found

    def walk_folders(
        self, limit: int, visit: Callable[[Candidate], bool | None], since: datetime | None = None,
    ) -> list[dict]:
        """Visit notices newest first; False stops the walk (older notices are not needed)."""
        if type(limit) is not int or limit < 1:
            raise ValueError("El limite de filas debe ser positivo.")
        identifiers = list(self._ids(self._query(since)))
        if len(identifiers) > limit:
            raise OutlookError(LIMIT_REACHED)
        rows = sorted(self._candidates(identifiers, None), key=lambda item: item[0], reverse=True)
        authorized = 0
        stopped = False
        for _stamp, message in rows:
            candidate = self._authorized(message)
            if candidate is None:
                continue
            authorized += 1
            if visit(candidate) is False:
                stopped = True
                break
        report = {"folder": "Gmail", "rows": len(rows), "authorized": authorized}
        if stopped:
            report["stopped_before_start"] = True
        return [report]

    def _history(self, start: str) -> tuple[list[str], str] | None:
        """Messages added since a history id, and the newest id; None when it expired."""
        identifiers: list[str] = []
        token: str | None = None
        while True:
            params: dict = {"startHistoryId": start, "historyTypes": "messageAdded", "maxResults": PAGE_SIZE}
            if token:
                params["pageToken"] = token
            try:
                data = self.client.get_json(f"{GMAIL_ROOT}/history", params)
            except GmailError as exc:
                if exc.status == 404:
                    return None
                raise
            records = data.get("history", [])
            if not isinstance(records, list):
                raise GmailError("Historial de Gmail no reconocido.")
            for record in records:
                for added in (record.get("messagesAdded", []) if isinstance(record, dict) else None) or []:
                    identifier = ((added or {}).get("message") or {}).get("id")
                    if not isinstance(identifier, str) or not identifier:
                        raise OutlookError("Falta identificador de mensaje en el historial de Gmail.")
                    identifiers.append(identifier)
            token = data.get("nextPageToken")
            if token is None:
                latest = data.get("historyId")
                if not isinstance(latest, str) or not latest.isdigit():
                    raise GmailError("Gmail no devolvio el identificador de historial.")
                return identifiers, latest
            if not isinstance(token, str):
                raise GmailError("Enlace de pagina de Gmail no reconocido.")

    def _current_history(self) -> str:
        latest = self.client.get_json(f"{GMAIL_ROOT}/profile").get("historyId")
        if not isinstance(latest, str) or not latest.isdigit():
            raise GmailError("Gmail no devolvio el identificador de historial.")
        return latest

    def walk_changes(
        self, state: dict[str, str], since: datetime, limit: int,
        visit: Callable[[Candidate], bool | None], save: Callable[[str, str], None],
    ) -> list[dict]:
        """Visit notices added since the saved history id; a full listing the first time.

        The history id is read before a full listing, so a message arriving meanwhile
        is seen again next time instead of being lost; repeats are skipped by the store.
        The new id is saved only after every notice was visited.
        """
        if since.tzinfo is None:
            raise ValueError("La fecha inicial necesita zona horaria.")
        if type(limit) is not int or limit < 1:
            raise ValueError("El limite de filas debe ser positivo.")
        changes = self._history(state[HISTORY_KEY]) if HISTORY_KEY in state else None
        initial = changes is None
        if changes is None:
            latest = self._current_history()
            identifiers = list(self._ids(self._query(since)))
            if len(identifiers) > limit:
                raise OutlookError(LIMIT_REACHED)  # this listing is of approved senders only
        else:
            identifiers, latest = changes
        rows = sorted(self._candidates(identifiers, since), key=lambda item: item[0])
        candidates = [candidate for _stamp, row in rows if (candidate := self._authorized(row)) is not None]
        authorized = len(candidates)
        if authorized > limit:
            raise OutlookError(LIMIT_REACHED)
        for candidate in candidates:
            visit(candidate)
        save(HISTORY_KEY, latest)
        report = {"folder": "Gmail", "rows": len(rows), "authorized": authorized, "incremental": True}
        if initial:
            report["initial"] = True
        return [report]

    def locate(self, sender: str, received: datetime, window: timedelta) -> list[Candidate]:
        """Authorized messages of one exact sender received around a moment, metadata only."""
        if sender not in self.approved_senders:
            raise ValueError("Remitente invalido para buscar un aviso en cola.")
        if received.tzinfo is None:
            raise ValueError("La fecha del aviso en cola necesita zona horaria.")
        start, end = received - window, received + window
        query = (
            f'from:("{sender}") after:{int((start - QUERY_MARGIN).timestamp())}'
            f" before:{int((end + QUERY_MARGIN).timestamp())}"
        )
        found = []
        for stamp, message in self._candidates(list(self._ids(query)), start):
            candidate = self._authorized(message) if stamp <= end else None
            if candidate is not None and candidate.sender == sender:
                found.append(candidate)
        return found

    def candidate(self) -> Candidate:
        """Newest authorized notice among the latest messages of the approved senders (spam and trash included)."""
        identifiers = list(islice(self._ids(self._query(None), self.pilot_window), self.pilot_window))
        for _stamp, message in sorted(self._candidates(identifiers, None), key=lambda item: item[0], reverse=True):
            candidate = self._authorized(message)
            if candidate is not None:
                return candidate
        raise OutlookError(
            f"No hay avisos de remitentes autorizados entre los {self.pilot_window} más recientes "
            "de Gmail. No se buscan ni abren mensajes fuera de esa lista."
        )

    def checkpoint_key(self, candidate: Candidate) -> str:
        return checkpoint_key(self.active_folder, candidate, self._received.get(candidate.item_id))

    def statement_files(
        self, sender: str, since: datetime, name_pattern, max_bytes: int,
    ) -> Iterator[StatementFile]:
        """PDF statements attached by one exact approved sender, read into memory only.

        Gmail's from: search also lists mail that only names the sender (in a display name,
        or beside another address): a message whose one sender is not exactly this one is
        skipped, as notices are. Only part names and sizes are requested, and only
        attachments matching the statement pattern and size limit are downloaded. One the
        sender made unusable, or that Gmail gives inline, is given without content.
        """
        if not EMAIL.fullmatch(sender) or any(char in sender for char in "\"(){}"):
            raise ValueError("Remitente de extractos invalido.")
        if since.tzinfo is None:
            raise ValueError("La fecha inicial de extractos necesita zona horaria.")
        query = f'from:("{sender}") has:attachment after:{int((since - QUERY_MARGIN).timestamp())}'
        for identifier in self._ids(query):
            url = f"{GMAIL_ROOT}/messages/{quote(identifier, safe='')}"
            message = self.client.get_json(url, {"format": "full", "fields": PARTS_FIELDS})
            if message.get("id") != identifier:
                raise OutlookError("Gmail devolvio otro correo al pedir un extracto.")
            header = _header(message, "From")
            addresses = getaddresses([header]) if header else []
            if len(addresses) != 1 or addresses[0][1].strip().lower() != sender:
                continue
            received = _received(message).isoformat()
            verified = sender_verified([
                str(item.get("value", "")) for item in message["payload"]["headers"]
                if isinstance(item, dict) and str(item.get("name", "")).lower() == "authentication-results"
            ], sender)
            for part in gmail_parts(message.get("payload") or {}):
                name, body = part.get("filename"), part.get("body") or {}
                if not isinstance(name, str) or not name_pattern.fullmatch(name):
                    continue
                size, attachment_id = body.get("size"), body.get("attachmentId")
                if type(size) is not int:
                    raise OutlookError("Adjunto de extracto con tamano no verificable.")
                if not 0 < size <= max_bytes:
                    yield StatementFile(name, None, received, verified, STATEMENT_SIZE)
                    continue
                if not isinstance(attachment_id, str):  # its content came inline, and it is never requested
                    yield StatementFile(name, None, received, verified, INLINE_STATEMENT)
                    continue
                data = self.client.get_json(f"{url}/attachments/{quote(attachment_id, safe='')}").get("data")
                if not isinstance(data, str):
                    raise OutlookError("Adjunto de extracto no reconocido.")
                try:
                    content = gmail_decode(data)
                except ValueError as exc:
                    raise OutlookError("Contenido de extracto no valido.") from exc
                if len(content) > max_bytes:
                    yield StatementFile(name, None, received, verified, STATEMENT_SIZE)
                    continue
                yield StatementFile(name, content, received, verified)

    def read(self, candidate: Candidate) -> Mail:
        data = self.client.get_json(
            f"{GMAIL_ROOT}/messages/{quote(candidate.item_id, safe='')}", {"format": "raw"},
        )
        encoded = data.get("raw")
        if data.get("id") != candidate.item_id or not isinstance(encoded, str):
            raise OutlookError("Gmail no devolvio el origen del aviso solicitado.")
        try:
            raw = gmail_decode(encoded)
        except ValueError as exc:
            raise OutlookError("Gmail devolvio un origen que no se puede decodificar.") from exc
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise MalformedNotice("Origen no UTF-8 estricto; requiere revision manual.") from exc
        return parse_source(text, candidate, self.origin)
