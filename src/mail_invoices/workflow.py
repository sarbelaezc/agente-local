from __future__ import annotations

from pathlib import Path

from mail_invoices.assist import complete_candidate
from mail_invoices.documents import (
    DocumentError,
    InvoiceCandidate,
    parse_document,
)
from shared.local_model import LocalModelError, OllamaJsonModel
from mail_invoices.ocr import TesseractOcr
from mail_invoices.review import ReviewItem
from mail_invoices.settings import MailSettings


def login(settings: MailSettings) -> int:
    """Sign in to the invoice mailbox in the system browser; the agent never sees the password."""
    from mail_invoices import mailbox

    account = mailbox.login(settings)
    service, permission = (
        ("Gmail", "gmail.modify") if settings.provider == "gmail" else ("Microsoft", "Mail.ReadWrite")
    )
    print(
        f"Sesión de {service} para facturas guardada para {account}. Permiso: {permission}; "
        "el agente solo lee correos y mueve los aprobados.",
        flush=True,
    )
    return 0


def _extract_file(
    path: Path, ocr: TesseractOcr, model: OllamaJsonModel | None
) -> tuple[list[tuple[InvoiceCandidate, tuple[str, ...], str | None]], list[dict]]:
    """Extracts candidates and model-review metadata from one local file."""
    member_errors: list[tuple[str, str]] = []
    try:
        candidates = parse_document(path.read_bytes(), path.name, ocr, member_errors)
    except DocumentError as exc:
        return [], [{"source": path.name, "error": str(exc), "requires_review": True}]
    issues = [
        {"source": source, "error": error, "requires_review": True}
        for source, error in member_errors
    ]
    results: list[tuple[InvoiceCandidate, tuple[str, ...], str | None]] = []
    for candidate in candidates:
        rejected: tuple[str, ...] = ()
        model_error = None
        if model is not None:
            try:
                assisted = complete_candidate(candidate, model)
                candidate, rejected = assisted.candidate, assisted.rejected
            except LocalModelError as exc:
                model_error = str(exc)
        results.append((candidate, rejected, model_error))
    return results, issues


def _build_ocr(settings: MailSettings) -> TesseractOcr:
    return TesseractOcr(settings.tesseract_executable, settings.tessdata_dir, settings.ocr_languages)


def _prefer_xml_candidates(items: list[ReviewItem]) -> list[ReviewItem]:
    """Keeps the XML representation when a ZIP contains its matching PDF."""
    selected = []
    zip_candidates: dict[tuple[str, str], int] = {}
    for item in items:
        archive, separator, _entry = item.candidate.source.rpartition(":")
        number = item.candidate.number
        if not separator or not number:
            selected.append(item)
            continue
        key = (archive, number.casefold())
        position = zip_candidates.get(key)
        if position is None:
            zip_candidates[key] = len(selected)
            selected.append(item)
        elif (
            item.candidate.method == "xml"
            and selected[position].candidate.method != "xml"
        ):
            selected[position] = item
    return selected
