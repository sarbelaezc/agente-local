from __future__ import annotations

import hashlib
import re
import zlib
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from io import BytesIO
from pathlib import PurePosixPath
from typing import Protocol
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile, ZipInfo

from defusedxml import ElementTree
from defusedxml.common import DefusedXmlException
from pypdf import PdfReader
from xml.etree.ElementTree import ParseError

from shared.pdf_errors import PDF_READ_ERRORS
from shared.pdf_text import PdfTooSlow, ReadingTime, page_texts

MAX_FILE_BYTES = 10 * 1024 * 1024
# Notices of a message's review, written after the attachment's name or alone.
TOO_LARGE = "supera los 10 MB"
NO_ATTACHMENTS = "El correo no trae adjuntos PDF, XML o ZIP."
NUMBER_MISMATCH = "El número del asunto no coincide con el del documento: "
MAX_ZIP_BYTES = 30 * 1024 * 1024
MAX_PDF_TEXT = 60000
PDF_SECONDS = 60.0  # time to read the text of all the PDFs of one message
EVIDENCE_CHARS = 8000
# What zipfile raises on a damaged archive or member, or on a compression it does not know.
ZIP_READ_ERRORS = (
    BadZipFile, NotImplementedError, RuntimeError, ValueError, KeyError, EOFError, OSError,
    zlib.error,
)
# zipfile bounds what it expands only for these; BZIP2 and LZMA expand whole whatever the
# archive declares.
ZIP_METHODS = {ZIP_STORED, ZIP_DEFLATED}
MAX_AMOUNT_DIGITS = 15
INVOICE_NS = "urn:oasis:names:specification:ubl:schema:xsd:Invoice-2"


class DocumentError(ValueError):
    pass


class PdfOcr(Protocol):
    def pdf_text(self, data: bytes) -> str:
        """Return text recognized locally from a scanned PDF."""
        ...


@dataclass(frozen=True)
class InvoiceCandidate:
    source: str
    digest: str
    number: str = ""
    legal_name: str = ""
    issued: date | None = None
    amount: Decimal | None = None
    currency: str = ""
    evidence: str = ""
    method: str = ""
    assisted_fields: tuple[str, ...] = ()
    descriptions: tuple[str, ...] = ()

    @property
    def requires_review(self) -> bool:
        """Anything not fully read from a UBL XML needs a human check of every field."""
        return self.method != "xml" or bool(self.missing_fields) or bool(self.assisted_fields)

    @property
    def missing_fields(self) -> tuple[str, ...]:
        values = {
            "number": self.number,
            "legal_name": self.legal_name,
            "issued": self.issued,
            "amount": self.amount,
            "currency": self.currency,
        }
        return tuple(key for key, value in values.items() if not value)


def _unique_match(pattern: str, text: str) -> str:
    # One space at most: the patterns are slow on the long runs a PDF may carry.
    flat = re.sub(r"\s+", " ", text)
    matches = {match.strip() for match in re.findall(pattern, flat, flags=re.I)}
    return matches.pop() if len(matches) == 1 else ""


def parse_money(text: str) -> Decimal:
    value = text.strip().replace("$", "").replace(" ", "").replace("\u00a0", "")
    if not re.fullmatch(r"\d+(?:[.,]\d+)*", value):
        raise DocumentError("Valor monetario inválido")
    if "," in value and "." in value:
        decimal_separator = "," if value.rfind(",") > value.rfind(".") else "."
        thousands_separator = "." if decimal_separator == "," else ","
        value = value.replace(thousands_separator, "").replace(decimal_separator, ".")
    elif "," in value or "." in value:
        separator = "," if "," in value else "."
        parts = value.split(separator)
        if len(parts) > 2 or len(parts[-1]) == 3:
            if not all(len(part) == 3 for part in parts[1:]):
                raise DocumentError("Separadores del valor ambiguos")
            value = "".join(parts)
        else:
            value = value.replace(separator, ".")
    # Only digits and one point remain, so the value is finite and never negative.
    try:
        return Decimal(value)
    except InvalidOperation as exc:
        raise DocumentError("Valor monetario inválido") from exc


def money_text(amount: Decimal) -> str:
    """The amount as parse_money reads it back: three decimals alone would pass for thousands."""
    text = format(amount.normalize(), "f")
    return text + "0" if len(text.partition(".")[2]) == 3 else text


class ContainerWithoutInvoice(DocumentError):
    """A DIAN AttachedDocument that carries only its validation response, no invoice.

    Some providers send it next to the invoice PDF; it is not an invoice itself.
    """


def _xml_invoice(data: bytes, source: str) -> InvoiceCandidate:
    try:
        root = ElementTree.fromstring(data, forbid_dtd=True)
        if root.tag.endswith("}AttachedDocument"):
            embedded = [
                node.text.strip()
                for node in root.iter()
                if node.tag.endswith("}Description")
                and node.text
                and "<Invoice" in node.text
            ]
            if not embedded:
                raise ContainerWithoutInvoice("El AttachedDocument no trae factura, solo su validación de la DIAN")
            if len(embedded) != 1:
                raise DocumentError("El AttachedDocument no contiene una sola factura sin ambigüedad")
            root = ElementTree.fromstring(embedded[0], forbid_dtd=True)
    except (ParseError, DefusedXmlException) as exc:
        raise DocumentError("XML de factura inválido o inseguro") from exc
    if root.tag != f"{{{INVOICE_NS}}}Invoice":
        raise DocumentError("El XML no es una factura UBL admitida")
    ns = {
        "cbc": "urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2",
        "cac": "urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2",
    }
    number = root.findtext("cbc:ID", default="", namespaces=ns).strip()
    legal = root.findtext(
        "cac:AccountingSupplierParty/cac:Party/cac:PartyLegalEntity/cbc:RegistrationName",
        default="", namespaces=ns,
    ).strip()
    issued_text = root.findtext("cbc:IssueDate", default="", namespaces=ns)
    payable = root.find("cac:LegalMonetaryTotal/cbc:PayableAmount", ns)
    try:
        issued = date.fromisoformat(issued_text) if issued_text else None
        amount = Decimal(payable.text) if payable is not None and payable.text else None
    except (ValueError, InvalidOperation) as exc:
        raise DocumentError("Fecha o valor inválido en el XML de la factura") from exc
    if amount is not None and (
        not amount.is_finite() or amount < 0 or amount.adjusted() >= MAX_AMOUNT_DIGITS
        or amount.as_tuple().exponent < -MAX_AMOUNT_DIGITS
    ):
        raise DocumentError("Valor inválido en el XML de la factura")
    currency = payable.attrib.get("currencyID", "") if payable is not None else ""
    descriptions = tuple(
        " ".join(node.text.split())[:500]
        for node in root.findall("cac:InvoiceLine/cac:Item/cbc:Description", ns)
        + root.findall("cac:InvoiceLine/cac:Item/cbc:Name", ns)
        if node.text and node.text.strip()
    )[:30]
    return InvoiceCandidate(
        source, hashlib.sha256(data).hexdigest(), number, legal, issued, amount,
        currency, "UBL Invoice: supplier, IssueDate and PayableAmount", "xml",
        descriptions=descriptions,
    )


def _pdf_text(data: bytes, reading: ReadingTime | None = None) -> str:
    try:
        reader = PdfReader(BytesIO(data))
        if reader.is_encrypted:
            raise DocumentError("PDF cifrado: requiere revisión manual")
        if len(reader.pages) > 30:
            raise DocumentError("El PDF supera el límite de 30 páginas")
        pieces = []
        size = 0
        for text in page_texts(reader.pages, reading):
            size += len(text)
            if size > MAX_PDF_TEXT:
                raise DocumentError("El texto del PDF supera el límite")
            pieces.append(text)
    except DocumentError:
        raise
    except PdfTooSlow as exc:
        raise DocumentError("El PDF tardó demasiado en leerse: requiere revisión manual") from exc
    except PDF_READ_ERRORS as exc:
        raise DocumentError("PDF ilegible: requiere revisión manual") from exc
    return "\n".join(pieces)


def _pdf_invoice(
    data: bytes, source: str, ocr: PdfOcr | None, reading: ReadingTime | None = None,
) -> InvoiceCandidate:
    text = _pdf_text(data, reading)
    method = "pdf_text"
    if not text.strip():
        if ocr is None:
            raise DocumentError("El PDF escaneado no tiene texto extraíble; requiere revisión manual")
        text = ocr.pdf_text(data)
        method = "ocr"
        if not text.strip():
            raise DocumentError("El OCR no encontró texto en el PDF escaneado; requiere revisión manual")
    if not re.search(r"\bfactura\b", text, flags=re.I):
        raise DocumentError("El PDF no se reconoce como factura")
    number = _unique_match(
        r"factura(?:\s+electr[oó]nica)?(?:\s+de\s+venta)?\s*"
        r"(?:n[oú]mero|n[uú]m\.?|nro\.?|no\.?|n[°º]|#)\s*:?\s*([A-Z0-9][A-Z0-9-]*)",
        text,
    )
    issued_text = _unique_match(
        r"fecha(?:\s+de)?\s+(?:emisi[oó]n|expedici[oó]n|factura)\s*:?\s*"
        r"(\d{4}-\d{2}-\d{2}|\d{2}/\d{2}/\d{4})", text,
    )
    total_text = _unique_match(
        r"(?:total\s+a\s+pagar|valor\s+total|total\s+factura)\s*:?\s*(?:COP\s*)?"
        r"\$?\s*(\d[\d.,]*)", text,
    )
    issued = None
    if issued_text:
        try:
            if "/" in issued_text:
                day, month, year = issued_text.split("/")
                issued = date(int(year), int(month), int(day))
            else:
                issued = date.fromisoformat(issued_text)
        except ValueError as exc:
            raise DocumentError("Fecha de la factura inválida en el PDF") from exc
    amount = parse_money(total_text) if total_text else None
    currency = "COP" if re.search(r"\bCOP\b", text) else ""
    return InvoiceCandidate(
        source=source, digest=hashlib.sha256(data).hexdigest(), number=number,
        issued=issued, amount=amount, currency=currency,
        evidence=text[:EVIDENCE_CHARS], method=method,
    )


def _zip_member(
    archive: ZipFile, entry: ZipInfo, source: str, ocr: PdfOcr | None,
    failures: list[tuple[str, DocumentError]], containers: list[DocumentError], reading: ReadingTime | None,
) -> list[InvoiceCandidate]:
    name = f"{source}:{entry.filename}"
    if entry.compress_type not in ZIP_METHODS:
        failures.append((name, DocumentError("Compresión no admitida dentro del ZIP: requiere revisión manual")))
        return []
    try:
        with archive.open(entry) as stream:
            content = stream.read(MAX_FILE_BYTES + 1)
    except ZIP_READ_ERRORS:
        failures.append((name, DocumentError("Documento dañado dentro del ZIP: requiere revisión manual")))
        return []
    try:
        return parse_document(content, name, ocr, reading=reading)
    except ContainerWithoutInvoice as exc:
        containers.append(exc)  # not an invoice: never blocks the invoice next to it
        return []
    except DocumentError as exc:
        failures.append((name, exc))
        return []


def rendered_xml(pdf_name: str, xmls: list[tuple[str, set[str]]]) -> int | None:
    """Return the only XML with this PDF's path stem or whose invoice number names it.

    DIAN names the attached document ``ad<name>.xml`` and the invoice's rendering
    ``<name>.pdf``, so that XML has this PDF's stem too. Some providers replace the
    rendering's ``fv`` with ``ad`` instead: ``ad<id>.xml`` and ``fv<id>.pdf``.
    """
    path = PurePosixPath(pdf_name.replace("\\", "/"))
    key = str(path.with_suffix("")).lower()
    attached = {str(path.with_name("ad" + stem)).lower() for stem in (path.stem, re.sub("(?i)^fv", "", path.stem))}
    words = set(re.split(r"[^0-9a-z-]+", path.stem.lower()))
    matches = [
        index for index, (xml_key, numbers) in enumerate(xmls)
        if xml_key == key or xml_key in attached or numbers & words
    ]
    return matches[0] if len(matches) == 1 else None


def zip_documents(archive: ZipFile) -> list[tuple[str, ZipInfo]]:
    """The PDF and XML entries of a ZIP as (suffix, entry), or DocumentError if any limit is exceeded."""
    entries = archive.infolist()
    if len(entries) > 100 or sum(entry.file_size for entry in entries) > MAX_ZIP_BYTES:
        raise DocumentError("El ZIP supera los límites")
    documents = []
    for entry in entries:
        if entry.is_dir():
            continue
        path = PurePosixPath(entry.filename.replace("\\", "/"))
        if path.is_absolute() or ".." in path.parts:
            raise DocumentError("El ZIP contiene una ruta insegura")
        if path.suffix.lower() not in (".pdf", ".xml"):
            continue
        if entry.flag_bits & 1 or entry.file_size > MAX_FILE_BYTES:
            raise DocumentError("El ZIP contiene un documento cifrado o demasiado grande")
        if entry.file_size > max(entry.compress_size, 1) * 200:
            raise DocumentError("La compresión del ZIP supera el límite")
        documents.append((path.suffix.lower(), entry))
    return documents


def parse_document(
    data: bytes, source: str, ocr: PdfOcr | None = None,
    member_errors: list[tuple[str, str]] | None = None, reading: ReadingTime | None = None,
) -> list[InvoiceCandidate]:
    """Parse local invoice bytes without extracting archives or following links.

    Scanned PDFs are only read when a local ``ocr`` engine is supplied. A ZIP member
    that fails raises, unless ``member_errors`` is given and another member is valid:
    then the failure is appended there as ``(member source, message)``. PDF text is not
    read once the ``reading`` time, which the PDFs of a message share, is spent.
    """
    if len(data) > MAX_FILE_BYTES:
        raise DocumentError("El adjunto supera el límite de 10 MB")
    suffix = PurePosixPath(source.replace("\\", "/")).suffix.lower()
    if suffix == ".xml":
        return [_xml_invoice(data, source)]
    if suffix == ".pdf":
        return [_pdf_invoice(data, source, ocr, reading)]
    if suffix != ".zip":
        raise DocumentError("Solo se admiten adjuntos XML, PDF y ZIP")
    candidates = []
    failures: list[tuple[str, DocumentError]] = []
    containers: list[DocumentError] = []
    try:
        archive = ZipFile(BytesIO(data))
    except ZIP_READ_ERRORS as exc:
        raise DocumentError("Adjunto ZIP inválido") from exc
    with archive:
        documents = zip_documents(archive)
        xmls: list[tuple[str, set[str]]] = []
        for entry in [entry for suffix, entry in documents if suffix == ".xml"]:
            parsed = _zip_member(archive, entry, source, ocr, failures, containers, reading)
            candidates.extend(parsed)
            # Only an XML that yielded an invoice can make its PDF a mere rendering.
            if parsed:
                key = str(PurePosixPath(entry.filename.replace("\\", "/")).with_suffix("")).lower()
                xmls.append((key, {c.number.lower() for c in parsed if c.number}))
        claimed: set[int] = set()
        for entry in [entry for suffix, entry in documents if suffix == ".pdf"]:
            pair = rendered_xml(entry.filename, xmls)
            # A PDF paired one-to-one with an XML is its DIAN graphic rendering; XML wins.
            if pair is not None and pair not in claimed:
                claimed.add(pair)
                continue
            candidates.extend(_zip_member(archive, entry, source, ocr, failures, containers, reading))
    if failures and (not candidates or member_errors is None):
        raise failures[0][1]
    if not candidates:
        raise containers[0] if containers else DocumentError("El ZIP no contiene facturas admitidas")
    if member_errors is not None:
        member_errors.extend((name, str(exc)) for name, exc in failures)
    return candidates
