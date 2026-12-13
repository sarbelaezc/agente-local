from __future__ import annotations

from datetime import date
from dataclasses import asdict, replace
from pathlib import Path

from mail_invoices.documents import (
    MAX_FILE_BYTES, NO_ATTACHMENTS, NUMBER_MISMATCH, PDF_SECONDS, TOO_LARGE, InvoiceCandidate,
    rendered_xml,
)
from mail_invoices.folders import IncomingMessage, bounded_context, suggest_folder
from mail_invoices.classification_decisions import ClassificationDecisionStore, decisions_path
from mail_invoices.mailbox import InvoiceMailbox, discover_folders, scan_candidates
from shared.local_model import LocalModelError, OllamaJsonModel
from shared.pdf_text import ReadingTime
from mail_invoices.settings import MailSettings, is_excluded_sender


def classify_messages(
    settings: MailSettings, days: int, *, limit: int, attachment_dir: Path, mailbox: InvoiceMailbox,
) -> dict:
    """Read each candidate, extract its invoices and suggest a destination. No move command is invoked.

    Opens at most ``limit`` candidates of the already open mailbox session and saves
    their attachments under ``attachment_dir``.
    """
    attachment_dir.mkdir(parents=True, exist_ok=True)
    settings = replace(settings, attachments_dir=attachment_dir)
    from mail_invoices.workflow import _build_ocr

    model = OllamaJsonModel(settings.ollama_url, settings.ollama_model)
    ocr = _build_ocr(settings)
    confirmed = ClassificationDecisionStore(decisions_path()).load()
    results = []
    folders = [folder.path for folder in discover_folders(mailbox)]
    messages = scan_candidates(mailbox, days, date.today())
    messages = [message for message in messages if not is_excluded_sender(message.sender, settings.excluded_senders)]
    messages = messages[:limit]
    for index, message in enumerate(messages, 1):
        # Errors block the approval and warnings do not. They are kept apart because a text
        # may start with the name of an attachment, which the sender chooses.
        result = {"sender": "", "subject": "", "errors": [], "warnings": [], "folder": None}
        results.append(result)
        try:
            detail = mailbox.message(message.id)
            sender, subject, body = detail.sender, detail.subject, detail.body
            result.update(sender=sender, subject=subject, conversation=detail.id)
            # Separate message directories prevent same-name attachment overwrites.
            paths, download_errors = mailbox.download_attachments(
                detail.id, settings.attachments_dir / f"classification-{index}",
            )
            result["errors"].extend(download_errors)
            result["body_digest"] = detail.body_digest
            if not paths:
                result["errors"].append(NO_ATTACHMENTS)
            items = review_items(paths, subject, ocr, model, result["errors"], result["warnings"])
            result["review_items"] = items
            for item in items:
                c = item.candidate
                fields = subject.split(";")
                if len(fields) >= 4 and c.number and fields[2].strip() != c.number:
                    result["warnings"].append(NUMBER_MISMATCH + c.number)
            incoming = incoming_message(sender, subject, body, items)
            result["classification_context"] = asdict(bounded_context(incoming))
            suggestion = suggest_folder(
                incoming, folders, rules=settings.folder_rules, model=model, confirmed_examples=confirmed,
            )
            result.update(folder=suggestion.folder, reason=suggestion.reason)
        # A MailboxError (session, Graph) is not caught: it stops the whole run.
        except (LookupError, OSError, ValueError, LocalModelError) as error:
            result["errors"].append(str(error))
    return {"messages": results}


def incoming_message(sender: str, subject: str, body: str, items: list) -> IncomingMessage:
    """The message as the folder suggestion sees it: an XML invoice sends no document text."""
    return IncomingMessage(
        sender, subject,
        items[0].candidate.legal_name if items else "",
        body=body,
        invoices=tuple({
            "supplier": item.candidate.legal_name,
            "descriptions": "\n".join(item.candidate.descriptions),
            "evidence": item.candidate.evidence if item.candidate.method != "xml" else "",
        } for item in items),
    )


# Invoices one message may bring to Ollama: twice the batch limit, since an XML and its
# PDF can each give one. Past it the message is left for manual review, read no further.
MAX_MESSAGE_CANDIDATES = 20
TOO_MANY_CANDIDATES = f"Más de {MAX_MESSAGE_CANDIDATES} facturas en los adjuntos: requiere revisión manual"


def review_items(paths: list[Path], subject: str, ocr, model, errors: list[str], warnings: list[str]) -> list:
    """The invoices found in a message's attachments; problems are added to errors or warnings.

    XML first: a loose PDF paired one-to-one with an XML is its graphic rendering,
    exactly as inside a ZIP, so it is not read, OCR'd or sent to Ollama.
    """
    from mail_invoices.workflow import _extract_file, _prefer_xml_candidates
    from mail_invoices.review import ReviewItem

    if ocr is not None:
        ocr.start_message()
    reading = ReadingTime(PDF_SECONDS)
    room = MAX_MESSAGE_CANDIDATES
    items = []
    xmls: list[tuple[str, set[str]]] = []
    claimed: set[int] = set()
    for path in sorted(paths, key=lambda item: item.suffix.lower() != ".xml"):
        if path.suffix.lower() == ".pdf":
            pair = rendered_xml(path.name, xmls)
            if pair is not None and pair not in claimed:
                claimed.add(pair)
                continue
        if path.stat().st_size > MAX_FILE_BYTES:
            errors.append(f"{path.name}: {TOO_LARGE}")
            path.unlink()
            continue
        if room < 0:
            break
        extracted, issues = _extract_file(path, ocr, model, reading, room=room)
        room -= len(extracted)
        # Only an XML that yielded an invoice can make its PDF a mere rendering.
        if path.suffix.lower() == ".xml" and extracted:
            xmls.append((path.stem.lower(), {c.number.lower() for c, _, _ in extracted if c.number}))
        errors.extend(f"{i['source']}: {i['error']}" for i in issues)
        for candidate, rejected, error in extracted:
            # Include archive name in identity, without merging different ZIPs.
            items.append(ReviewItem(_with_archive_path(candidate, path), subject, rejected, error))
    if room < 0:
        errors.append(TOO_MANY_CANDIDATES)
    return _prefer_xml_candidates(items, warnings)


def _with_archive_path(candidate: InvoiceCandidate, path: Path) -> InvoiceCandidate:
    source = f"{path.parent.name}/{path.name}"
    if ":" in candidate.source:
        source = f"{source}:{candidate.source.split(':', 1)[1]}"
    return replace(candidate, source=source)
