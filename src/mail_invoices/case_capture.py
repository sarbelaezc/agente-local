"""Evaluation cases from invoices already filed and registered: read-only on the mailbox and the workbook.

Each filed message gives a folder case (the folder it is in). Each invoice PDF that matches
exactly one workbook row gives a fields case (the values the person approved). The
attachments live in a temporary folder that is deleted at the end; only the cases remain.
"""
from __future__ import annotations

import hashlib
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from mail_invoices.assist import grounded
from mail_invoices.classification import incoming_message, review_items
from mail_invoices.documents import MAX_FILE_BYTES, ZIP_METHODS, ZIP_READ_ERRORS, DocumentError, _pdf_invoice, zip_documents
from mail_invoices.folders import model_view
from mail_invoices.mailbox import InvoiceMailbox, discover_folders
from mail_invoices.model_cases import FieldCase, FolderCase, real_dir, write_case
from mail_invoices.settings import MailSettings, is_excluded_sender
from mail_invoices.workbook import InvoiceWorkbook, RegisteredRow

DAYS = 365
PER_FOLDER = 20


@dataclass
class CaptureSummary:
    folders: int = 0
    messages: int = 0
    folder_cases: int = 0
    field_cases: int = 0
    unmatched: int = 0
    existing: int = 0


def _pdfs(paths: list[Path]) -> Iterator[tuple[str, bytes]]:
    """Every PDF of the attachments, loose or inside a ZIP, within the same size limits as a batch."""
    for path in paths:
        suffix = path.suffix.lower()
        if suffix == ".pdf" and path.stat().st_size <= MAX_FILE_BYTES:
            yield path.name, path.read_bytes()
        elif suffix == ".zip" and path.stat().st_size <= MAX_FILE_BYTES:
            try:
                with ZipFile(BytesIO(path.read_bytes())) as archive:
                    # Read whole before yielding: a damaged member skips the ZIP, not the capture.
                    found = [
                        (f"{path.name}:{entry.filename}", archive.read(entry))
                        for kind, entry in zip_documents(archive)
                        if kind == ".pdf" and entry.compress_type in ZIP_METHODS
                    ]
            except ZIP_READ_ERRORS:  # DocumentError included
                continue  # a ZIP a batch would refuse, or that cannot be read: nothing to measure
            yield from found


def expected_fields(text: str, rows: list[RegisteredRow]) -> dict[str, str] | None:
    """The approved values of the only workbook invoice this text shows, or None.

    A row with a number matches by number and supplier; an older row without one, by
    supplier, date and amount. Only values the app could accept (found in the text) count.
    """
    found = []
    for row in rows:
        if not grounded("legal_name", row.legal_name, text):
            continue
        if row.number:
            matches = bool(grounded("number", row.number, text))
        else:
            matches = bool(grounded("issued", row.issued.isoformat(), text) and grounded("amount", format(row.amount, "f"), text))
        if not matches:
            continue
        values = {
            "number": row.number, "legal_name": row.legal_name,
            "issued": row.issued.isoformat(), "amount": format(row.amount, "f"), "currency": "COP",
        }
        expected = {field: value for field, value in values.items() if value and grounded(field, value, text)}
        if expected not in found:
            found.append(expected)
    return found[0] if len(found) == 1 else None


def capture_cases(
    settings: MailSettings, mailbox: InvoiceMailbox, data_dir: Path, today: date, ocr,
) -> CaptureSummary:
    """Write the cases of the last year's filed messages, up to PER_FOLDER per folder.

    Nothing is moved, labelled or written to the workbook; existing case files are kept.
    """
    rows = InvoiceWorkbook(settings.workbook, settings.backup_dir, settings.sheet).registered_rows()
    folders = discover_folders(mailbox)
    paths = tuple(folder.path for folder in folders)
    target = real_dir(data_dir)
    summary = CaptureSummary(folders=len(folders))
    settings.attachments_dir.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="invoice-cases-", dir=settings.attachments_dir) as run_dir:
        for folder in folders:
            for listed in mailbox.folder_messages(folder, DAYS, today, PER_FOLDER):
                if is_excluded_sender(listed.sender, settings.excluded_senders):
                    continue
                summary.messages += 1
                detail = mailbox.message(listed.id)
                files, _ = mailbox.download_attachments(detail.id, Path(run_dir) / f"m{summary.messages}")
                # Without the model: the values as the parser reads them, before any completion.
                items = review_items(files, detail.subject, ocr, None, [], [])
                if items:
                    message = model_view(incoming_message(detail.sender, detail.subject, detail.body, items))
                    identity = hashlib.sha256(detail.id.encode("utf-8")).hexdigest()
                    case = FolderCase(identity, "real", "Carpeta donde está archivado", paths, message, (), folder.path)
                    _count(summary, write_case(target, case), "folder_cases")
                for name, data in _pdfs(files):
                    try:
                        text = _pdf_invoice(data, name, ocr).evidence
                    except DocumentError:
                        continue  # not an invoice PDF, or unreadable: nothing to measure
                    expected = expected_fields(text, rows)
                    if expected is None:
                        summary.unmatched += 1
                        continue
                    identity = hashlib.sha256(data).hexdigest()
                    case = FieldCase(identity, "real", "Valores aprobados en el Excel", text, expected)
                    _count(summary, write_case(target, case), "field_cases")
    return summary


def _count(summary: CaptureSummary, written: bool, kind: str) -> None:
    if written:
        setattr(summary, kind, getattr(summary, kind) + 1)
    else:
        summary.existing += 1
