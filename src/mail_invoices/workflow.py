from __future__ import annotations

from pathlib import Path

from mail_invoices.assist import complete_candidate
from mail_invoices.documents import (
    DocumentError,
    InvoiceCandidate,
    parse_document,
)
from shared.local_model import LocalModelError, OllamaJsonModel
from shared.pdf_text import ReadingTime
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
    path: Path, ocr: TesseractOcr, model: OllamaJsonModel | None, reading: ReadingTime | None = None,
    room: int | None = None,
) -> tuple[list[tuple[InvoiceCandidate, tuple[str, ...], str | None]], list[dict]]:
    """Extracts candidates and model-review metadata from one local file.

    Only the first ``room`` candidates go to the model: the message is already over its limit.
    """
    member_errors: list[tuple[str, str]] = []
    try:
        candidates = parse_document(path.read_bytes(), path.name, ocr, member_errors, reading)
    except DocumentError as exc:
        return [], [{"source": path.name, "error": str(exc), "requires_review": True}]
    issues = [
        {"source": source, "error": error, "requires_review": True}
        for source, error in member_errors
    ]
    results: list[tuple[InvoiceCandidate, tuple[str, ...], str | None]] = []
    for position, candidate in enumerate(candidates):
        rejected: tuple[str, ...] = ()
        model_error = None
        if model is not None and (room is None or position < room):
            try:
                assisted = complete_candidate(candidate, model)
                candidate, rejected = assisted.candidate, assisted.rejected
            except LocalModelError as exc:
                model_error = str(exc)
        results.append((candidate, rejected, model_error))
    return results, issues


def _build_ocr(settings: MailSettings) -> TesseractOcr:
    return TesseractOcr(settings.tesseract_executable, settings.tessdata_dir, settings.ocr_languages)


def _disagree(first: InvoiceCandidate, second: InvoiceCandidate) -> bool:
    """Two documents state a different date or amount, or two XMLs a different supplier."""
    names = [" ".join(c.legal_name.split()).casefold() for c in (first, second)]
    return any(a not in (None, "") and b not in (None, "") and a != b for a, b in (
        (first.issued, second.issued), (first.amount, second.amount),
        # Read from a PDF, the supplier's name may simply be written differently.
        names if first.method == second.method == "xml" else ("", ""),
    ))


def _prefer_xml_candidates(items: list[ReviewItem], warnings: list[str]) -> list[ReviewItem]:
    """Keeps one document per invoice number of a ZIP, the XML before its PDF.

    Two XMLs, or two PDFs, with one number and different data are different invoices:
    both stay. An XML prevails over a PDF that disagrees, with a warning.
    """
    selected: set[int] = set()
    kept: dict[tuple[str, str], list[InvoiceCandidate]] = {}
    for index in sorted(range(len(items)), key=lambda at: items[at].candidate.method != "xml"):
        candidate = items[index].candidate
        archive, separator, _entry = candidate.source.rpartition(":")
        if separator and candidate.number:
            rivals = kept.setdefault((archive, candidate.number.casefold()), [])
            if not all(_disagree(rival, candidate) for rival in rivals):
                continue
            if rivals and candidate.method != "xml" and rivals[0].method == "xml":
                warnings.append(
                    f"El PDF de la factura {candidate.number} dice otra fecha u otro valor que su XML; "
                    "se muestran los del XML."
                )
                continue
            rivals.append(candidate)
        selected.add(index)
    return [items[index] for index in sorted(selected)]
