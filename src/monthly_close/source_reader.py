from __future__ import annotations

import hashlib
import json
import re
from email import policy
from email.message import EmailMessage
from email.parser import Parser
from email.utils import getaddresses, parsedate_to_datetime
from html.parser import HTMLParser

from monthly_close.domain import clean_text
from monthly_close.extraction import Mail
from shared.mail_api import closed_markup
from monthly_close.outlook import Candidate, MalformedNotice, OutlookError


def checkpoint_key(folder: object, candidate: Candidate, received: str | None) -> str:
    """Hash of a notice's folder and list metadata, to resume a walk; never message text."""
    if received is None:
        raise OutlookError("Aviso desconocido para este recorrido; no hay punto de reanudacion.")
    return hashlib.sha256(json.dumps(
        [folder, candidate.item_id, candidate.sender, candidate.subject, received],
        sort_keys=True, ensure_ascii=False,
    ).encode()).hexdigest()


def unreadable_id(origin: str, candidate: Candidate, received: str) -> str:
    """Queue identity of a notice without a usable Message-ID.

    Made of its list metadata, not the provider's id, which changes when it is moved.
    """
    return hashlib.sha256(json.dumps(
        ["unreadable", origin, candidate.sender, candidate.subject, received], ensure_ascii=False,
    ).encode()).hexdigest()


MAX_SOURCE_CHARS = 2_000_000
MAX_AUTH_CHARS = 10_000


def sender_verified(results: list[str], address: str) -> bool:
    """Whether the mailbox provider says the sender's own domain passed DMARC.

    results are the Authentication-Results headers in order. Only the first one counts:
    the provider adds its own above whatever the sender wrote. Gmail names the
    organization's domain (bank.com) for a sender in a subdomain (notices.bank.com), which
    DMARC checks as one. A missing or ambiguous result is not a pass.
    """
    if not results or len(results[0]) > MAX_AUTH_CHARS:
        return False
    text = re.sub(r'"[^"]*"', "", results[0])
    while (shorter := re.sub(r"\([^()]*\)", " ", text)) != text:
        text = shorter
    found = [part.lower().split() for part in text.split(";") if part.strip().lower().startswith("dmarc=")]
    if len(found) != 1 or found[0][0] != "dmarc=pass":
        return False
    checked = [word.removeprefix("header.from=") for word in found[0] if word.startswith("header.from=")]
    domain = address.rpartition("@")[2].lower()
    return len(checked) == 1 and (
        checked[0] == domain or ("." in checked[0].strip(".") and domain.endswith("." + checked[0]))
    )


class _BodyText(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.hidden: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"head", "script", "style", "noscript", "iframe", "object"}:
            self.hidden.append(tag)
        if not self.hidden and tag in {"br", "p", "div", "tr", "li", "h1", "h2", "td"}:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if self.hidden and self.hidden[-1] == tag:
            self.hidden.pop()
        if not self.hidden and tag in {"p", "div", "tr", "li", "td"}:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self.hidden:
            self.parts.append(data)


def parse_source(raw: str, candidate: Candidate, origin: str) -> Mail:
    """Validate RFC headers and decode only the message text, never attachments.

    Every failure is a MalformedNotice: it speaks of this message, not of the mailbox.
    """
    if not raw or len(raw) > MAX_SOURCE_CHARS:
        raise MalformedNotice("Origen ausente o demasiado grande para el piloto.")
    message = Parser(_class=EmailMessage, policy=policy.default).parsestr(raw)
    if message.defects:
        raise MalformedNotice("Origen MIME defectuoso; requiere revision manual.")
    for name in ("From", "Subject", "Message-ID", "Date"):
        headers = message.get_all(name, [])
        if len(headers) != 1 or getattr(headers[0], "defects", ()):
            raise MalformedNotice(f"Encabezado {name} ausente, defectuoso o ambiguo.")
    addresses = getaddresses([str(message["From"])])
    if len(addresses) != 1 or addresses[0][1].lower() != candidate.sender:
        raise MalformedNotice("El remitente del origen no corresponde al resultado autorizado.")
    try:
        subject = clean_text(str(message["Subject"]), 300)
    except ValueError as exc:
        raise MalformedNotice("Asunto ausente o no valido en el origen.") from exc
    if subject != candidate.subject:
        raise MalformedNotice("El asunto del origen no corresponde al resultado seleccionado.")
    message_id = str(message["Message-ID"]).strip()
    if not re.fullmatch(r"<[^<>\s]+@[^<>\s]+>", message_id):
        raise MalformedNotice("Message-ID no valido; no se usa el identificador de conversacion.")
    received = message.get_all("Received", [])
    if not received:
        raise MalformedNotice("Falta la fecha de recepcion del origen.")
    try:
        sent = parsedate_to_datetime(str(message["Date"]))
        stamp = parsedate_to_datetime(str(received[0]).rsplit(";", 1)[-1].strip())
    except (ValueError, TypeError, IndexError) as exc:
        raise MalformedNotice("Fecha RFC no reconocida; no se supone UTC.") from exc
    if sent.tzinfo is None or stamp.tzinfo is None:
        raise MalformedNotice("Las fechas del origen requieren zona horaria explicita.")
    part = message.get_body(preferencelist=("plain", "html"))
    if part is None or part.get_content_disposition() == "attachment":
        raise MalformedNotice("No hay cuerpo de texto sin adjuntos para procesar.")
    try:
        content = part.get_content(errors="strict")
    except (LookupError, UnicodeError, ValueError) as exc:
        raise MalformedNotice("No se pudo decodificar el texto del aviso.") from exc
    if not isinstance(content, str) or part.defects:
        raise MalformedNotice("Cuerpo MIME defectuoso o no textual.")
    if part.get_content_type() == "text/html":
        parser = _BodyText()
        parser.feed(closed_markup(content))
        parser.close()
        content = "".join(parser.parts)
    try:
        body = clean_text(content, 40000)
    except ValueError as exc:
        raise MalformedNotice("Texto del aviso vacio o demasiado largo.") from exc
    identifier = hashlib.sha256((origin + "\n" + message_id).encode()).hexdigest()
    verified = sender_verified([str(value) for value in message.get_all("Authentication-Results", [])], candidate.sender)
    if verified:
        return Mail(identifier, candidate.sender, subject, stamp.isoformat(), body)
    # Anyone can copy a Message-ID: an unverified notice never takes the identity of the genuine one.
    own = hashlib.sha256((identifier + "\nunverified").encode()).hexdigest()
    return Mail(own, candidate.sender, subject, stamp.isoformat(), body, False, identifier)
