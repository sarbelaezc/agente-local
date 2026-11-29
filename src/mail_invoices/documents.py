from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from io import BytesIO
from pathlib import PurePosixPath
from typing import Protocol
from zipfile import BadZipFile, ZipFile, ZipInfo

from defusedxml import ElementTree
from defusedxml.common import DefusedXmlException
from pypdf import PdfReader
from xml.etree.ElementTree import ParseError

from shared.pdf_errors import PDF_READ_ERRORS

MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_ZIP_BYTES = 30 * 1024 * 1024
MAX_PDF_TEXT = 60000
EVIDENCE_CHARS = 8000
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
    matches = {match.strip() for match in re.findall(pattern, text, flags=re.I)}
    return matches.pop() if len(matches) == 1 else ""


def parse_money(text: str) -> Decimal:
    value = text.strip().replace("$", "").replace(" ", "").replace("\u00a0", "")
    if not re.fullmatch(r"\d+(?:[.,]\d+)*", value):
        raise DocumentError("Invalid monetary value")
    if "," in value and "." in value:
        decimal_separator = "," if value.rfind(",") > value.rfind(".") else "."
        thousands_separator = "." if decimal_separator == "," else ","
        value = value.replace(thousands_separator, "").replace(decimal_separator, ".")
    elif "," in value or "." in value:
        separator = "," if "," in value else "."
        parts = value.split(separator)
        if len(parts) > 2 or len(parts[-1]) == 3:
            if not all(len(part) == 3 for part in parts[1:]):
                raise DocumentError("Ambiguous monetary separators")
            value = "".join(parts)
        else:
            value = value.replace(separator, ".")
    try:
        result = Decimal(value)
    except InvalidOperation as exc:
        raise DocumentError("Invalid monetary value") from exc
    if not result.is_finite() or result < 0:
        raise DocumentError("Invalid monetary value")
    return result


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
                raise ContainerWithoutInvoice("AttachedDocument carries no invoice, only its DIAN validation")
            if len(embedded) != 1:
                raise DocumentError("AttachedDocument does not contain one unambiguous invoice")
            root = ElementTree.fromstring(embedded[0], forbid_dtd=True)
    except (ParseError, DefusedXmlException) as exc:
        raise DocumentError("Invalid or unsafe invoice XML") from exc
    if root.tag != f"{{{INVOICE_NS}}}Invoice":
        raise DocumentError("XML is not a supported UBL invoice")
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
        raise DocumentError("Invalid XML invoice date or amount") from exc
    if amount is not None and (not amount.is_finite() or amount < 0):
        raise DocumentError("Invalid XML invoice amount")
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


def _pdf_text(data: bytes) -> str:
    try:
        reader = PdfReader(BytesIO(data))
        if reader.is_encrypted:
            raise DocumentError("Encrypted PDF requires manual review")
        if len(reader.pages) > 30:
            raise DocumentError("PDF exceeds the 30-page pilot limit")
        pieces = []
        size = 0
        for page in reader.pages:
            text = page.extract_text() or ""
            size += len(text)
            if size > MAX_PDF_TEXT:
                raise DocumentError("PDF text exceeds the pilot limit")
            pieces.append(text)
    except DocumentError:
        raise
    except PDF_READ_ERRORS as exc:
        raise DocumentError("Unreadable PDF requires manual review") from exc
    return "\n".join(pieces)


def _pdf_invoice(data: bytes, source: str, ocr: PdfOcr | None) -> InvoiceCandidate:
    text = _pdf_text(data)
    method = "pdf_text"
    if not text.strip():
        if ocr is None:
            raise DocumentError("Scanned PDF has no extractable text; manual review required")
        text = ocr.pdf_text(data)
        method = "ocr"
        if not text.strip():
            raise DocumentError("OCR found no text in the scanned PDF; manual review required")
    if not re.search(r"\bfactura\b", text, flags=re.I):
        raise DocumentError("PDF is not identifiable as an invoice")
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
            raise DocumentError("Invalid PDF invoice date") from exc
    amount = parse_money(total_text) if total_text else None
    currency = "COP" if re.search(r"\bCOP\b", text) else ""
    return InvoiceCandidate(
        source=source, digest=hashlib.sha256(data).hexdigest(), number=number,
        issued=issued, amount=amount, currency=currency,
        evidence=text[:EVIDENCE_CHARS], method=method,
    )


def _zip_member(
    archive: ZipFile, entry: ZipInfo, source: str, ocr: PdfOcr | None,
    failures: list[tuple[str, DocumentError]], containers: list[DocumentError] | None = None,
) -> list[InvoiceCandidate]:
    name = f"{source}:{entry.filename}"
    with archive.open(entry) as stream:
        content = stream.read(MAX_FILE_BYTES + 1)
    try:
        return parse_document(content, name, ocr)
    except ContainerWithoutInvoice as exc:
        if containers is None:
            failures.append((name, exc))
        else:
            containers.append(exc)  # not an invoice: never blocks the invoice next to it
        return []
    except DocumentError as exc:
        failures.append((name, exc))
        return []


def rendered_xml(pdf_name: str, xmls: list[tuple[str, set[str]]]) -> int | None:
    """Return the only XML with this PDF's path stem or whose invoice number names it."""
    path = PurePosixPath(pdf_name.replace("\\", "/"))
    key = str(path.with_suffix("")).lower()
    words = set(re.split(r"[^0-9a-z-]+", path.stem.lower()))
    matches = [
        index for index, (xml_key, numbers) in enumerate(xmls)
        if xml_key == key or numbers & words
    ]
    return matches[0] if len(matches) == 1 else None


def parse_document(
    data: bytes, source: str, ocr: PdfOcr | None = None,
    member_errors: list[tuple[str, str]] | None = None,
) -> list[InvoiceCandidate]:
    """Parse local invoice bytes without extracting archives or following links.

    Scanned PDFs are only read when a local ``ocr`` engine is supplied. A ZIP member
    that fails raises, unless ``member_errors`` is given and another member is valid:
    then the failure is appended there as ``(member source, message)``.
    """
    if len(data) > MAX_FILE_BYTES:
        raise DocumentError("Attachment exceeds the 10 MB pilot limit")
    suffix = PurePosixPath(source.replace("\\", "/")).suffix.lower()
    if suffix == ".xml":
        return [_xml_invoice(data, source)]
    if suffix == ".pdf":
        return [_pdf_invoice(data, source, ocr)]
    if suffix != ".zip":
        raise DocumentError("Only XML, PDF and ZIP attachments are supported")
    candidates = []
    failures: list[tuple[str, DocumentError]] = []
    containers: list[DocumentError] = []
    try:
        with ZipFile(BytesIO(data)) as archive:
            entries = archive.infolist()
            if len(entries) > 100 or sum(entry.file_size for entry in entries) > MAX_ZIP_BYTES:
                raise DocumentError("ZIP exceeds the pilot limits")
            documents = []
            for entry in entries:
                if entry.is_dir():
                    continue
                path = PurePosixPath(entry.filename.replace("\\", "/"))
                if path.is_absolute() or ".." in path.parts:
                    raise DocumentError("ZIP contains an unsafe path")
                if path.suffix.lower() not in (".pdf", ".xml"):
                    continue
                if entry.flag_bits & 1 or entry.file_size > MAX_FILE_BYTES:
                    raise DocumentError("ZIP contains an encrypted or oversized document")
                if entry.file_size > max(entry.compress_size, 1) * 200:
                    raise DocumentError("ZIP compression ratio exceeds the pilot limit")
                documents.append((path.suffix.lower(), entry))
            xmls: list[tuple[str, set[str]]] = []
            for entry in [entry for suffix, entry in documents if suffix == ".xml"]:
                parsed = _zip_member(archive, entry, source, ocr, failures, containers)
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
                candidates.extend(_zip_member(archive, entry, source, ocr, failures))
    except BadZipFile as exc:
        raise DocumentError("Invalid ZIP attachment") from exc
    if failures and (not candidates or member_errors is None):
        raise failures[0][1]
    if not candidates:
        raise containers[0] if containers else DocumentError("ZIP contains no supported invoices")
    if member_errors is not None:
        member_errors.extend((name, str(exc)) for name, exc in failures)
    return candidates
