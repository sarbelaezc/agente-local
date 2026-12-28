import time
from datetime import date
from decimal import Decimal
from io import BytesIO
from zipfile import ZipFile

import pytest
from pypdf import PdfWriter
from pypdf.generic import (
    DecodedStreamObject,
    DictionaryObject,
    NameObject,
)

from mail_invoices.documents import DocumentError, money_text, parse_document, parse_money

XML = b"""<Invoice xmlns="urn:oasis:names:specification:ubl:schema:xsd:Invoice-2"
xmlns:cbc="urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2"
xmlns:cac="urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2">
<cbc:ID>TEST-001</cbc:ID><cbc:IssueDate>2024-01-02</cbc:IssueDate>
<cac:AccountingSupplierParty><cac:Party><cac:PartyLegalEntity>
<cbc:RegistrationName>Example supplier SAS</cbc:RegistrationName>
</cac:PartyLegalEntity></cac:Party></cac:AccountingSupplierParty>
<cac:LegalMonetaryTotal><cbc:PayableAmount currencyID="COP">1234.56</cbc:PayableAmount>
</cac:LegalMonetaryTotal></Invoice>"""


def test_xml_supplier_total_and_all_years_are_preserved():
    invoice = parse_document(XML, "invoice.xml")[0]
    assert invoice.number == "TEST-001"
    assert invoice.legal_name == "Example supplier SAS"
    assert invoice.issued == date(2024, 1, 2)
    assert invoice.amount == Decimal("1234.56")
    assert invoice.currency == "COP"
    assert not invoice.missing_fields


@pytest.mark.parametrize("written", [
    "150000.000", "1234.567", "1234.56", "100", "1500000", "0.5", "1E+5", "12.3400",
])
def test_the_amount_of_an_xml_reads_back_as_the_same_money(written):
    data = XML.replace(b"1234.56", written.encode())
    amount = parse_document(data, "invoice.xml")[0].amount
    assert parse_money(money_text(amount)) == Decimal(written)


@pytest.mark.parametrize("written", ["1E+999999", "1E-999999", "9" * 16, "NaN"])
def test_an_impossible_xml_amount_is_refused(written):
    with pytest.raises(DocumentError, match="Valor inválido"):
        parse_document(XML.replace(b"1234.56", written.encode()), "invoice.xml")


def test_a_pdf_with_long_runs_of_spaces_is_read_at_once():
    text = "factura no. FE-9 total factura" + " " * 50_000 + "$ 1.000 fecha de emision" + " " * 5_000
    started = time.perf_counter()
    [invoice] = parse_document(_blank_pdf(), "a.pdf", ocr=TextOcr(text))
    assert (invoice.number, invoice.amount) == ("FE-9", Decimal("1000"))
    assert time.perf_counter() - started < 5


def test_zip_xml_is_read_without_extracting_files():
    stream = BytesIO()
    with ZipFile(stream, "w") as archive:
        archive.writestr("documents/invoice.xml", XML)
    assert parse_document(stream.getvalue(), "invoice.zip")[0].number == "TEST-001"


def _blank_pdf() -> bytes:
    writer = PdfWriter()
    writer.add_blank_page(width=600, height=800)
    stream = BytesIO()
    writer.write(stream)
    return stream.getvalue()


def test_zip_pdf_rendering_of_xml_invoice_is_not_parsed():
    stream = BytesIO()
    with ZipFile(stream, "w") as archive:
        archive.writestr("invoice.xml", XML)
        archive.writestr("invoice.pdf", _blank_pdf())
    candidates = parse_document(stream.getvalue(), "invoice.zip")
    assert [(c.number, c.method) for c in candidates] == [("TEST-001", "xml")]


def test_zip_pdf_named_like_its_dian_attached_document_is_not_parsed():
    # DIAN names the attached document "ad<name>.xml" and the invoice's rendering "<name>.pdf".
    stream = BytesIO()
    with ZipFile(stream, "w") as archive:
        archive.writestr("adfv0890.xml", XML)
        archive.writestr("fv0890.pdf", _blank_pdf())
    candidates = parse_document(stream.getvalue(), "invoice.zip")
    assert [(c.number, c.method) for c in candidates] == [("TEST-001", "xml")]

    stream = BytesIO()
    with ZipFile(stream, "w") as archive:
        archive.writestr("adfv0890.xml", XML)
        archive.writestr("fv0891.pdf", _blank_pdf())
    with pytest.raises(DocumentError, match="PDF escaneado"):
        parse_document(stream.getvalue(), "invoice.zip")


def test_zip_pdf_whose_fv_prefix_becomes_ad_in_the_attached_document_is_not_parsed():
    # Some providers replace the "fv" of the rendering with "ad" instead of adding it.
    stream = BytesIO()
    with ZipFile(stream, "w") as archive:
        archive.writestr("ad0890.xml", XML)
        archive.writestr("fv0890.pdf", _blank_pdf())
    candidates = parse_document(stream.getvalue(), "invoice.zip")
    assert [(c.number, c.method) for c in candidates] == [("TEST-001", "xml")]

    stream = BytesIO()
    with ZipFile(stream, "w") as archive:
        archive.writestr("ad0890.xml", XML)
        archive.writestr("fv0891.pdf", _blank_pdf())
    with pytest.raises(DocumentError, match="PDF escaneado"):
        parse_document(stream.getvalue(), "invoice.zip")


def test_zip_extra_pdf_without_xml_pair_is_still_parsed():
    stream = BytesIO()
    with ZipFile(stream, "w") as archive:
        archive.writestr("invoice.xml", XML)
        archive.writestr("invoice.pdf", _blank_pdf())
        archive.writestr("other.pdf", _blank_pdf())
    with pytest.raises(DocumentError, match="PDF escaneado"):
        parse_document(stream.getvalue(), "invoice.zip")


def test_zip_unpaired_pdf_is_parsed_even_when_counts_match():
    stream = BytesIO()
    with ZipFile(stream, "w") as archive:
        archive.writestr("invoice.xml", XML)
        archive.writestr("other.pdf", _blank_pdf())
    with pytest.raises(DocumentError, match="PDF escaneado"):
        parse_document(stream.getvalue(), "invoice.zip")


def test_zip_failed_pdf_is_reported_without_losing_valid_xml():
    stream = BytesIO()
    with ZipFile(stream, "w") as archive:
        archive.writestr("invoice.xml", XML)
        archive.writestr("other.pdf", _blank_pdf())
    errors = []
    candidates = parse_document(stream.getvalue(), "invoice.zip", member_errors=errors)
    assert [(c.number, c.method) for c in candidates] == [("TEST-001", "xml")]
    assert len(errors) == 1 and errors[0][0] == "invoice.zip:other.pdf"
    assert "PDF escaneado" in errors[0][1]

    stream = BytesIO()
    with ZipFile(stream, "w") as archive:
        archive.writestr("other.pdf", _blank_pdf())
    with pytest.raises(DocumentError, match="PDF escaneado"):
        parse_document(stream.getvalue(), "invoice.zip", member_errors=[])


def test_zip_pdf_named_by_invoice_number_is_paired_once():
    stream = BytesIO()
    with ZipFile(stream, "w") as archive:
        archive.writestr("ad0900.xml", XML)
        archive.writestr("Factura_TEST-001.pdf", _blank_pdf())
    candidates = parse_document(stream.getvalue(), "invoice.zip")
    assert [(c.number, c.method) for c in candidates] == [("TEST-001", "xml")]

    stream = BytesIO()
    with ZipFile(stream, "w") as archive:
        archive.writestr("ad0900.xml", XML)
        archive.writestr("ad0900.pdf", _blank_pdf())
        archive.writestr("TEST-001.pdf", _blank_pdf())
    with pytest.raises(DocumentError, match="PDF escaneado"):
        parse_document(stream.getvalue(), "invoice.zip")

    stream = BytesIO()
    with ZipFile(stream, "w") as archive:
        archive.writestr("ad0900.xml", XML)
        archive.writestr("otros/ad0900.pdf", _blank_pdf())
    with pytest.raises(DocumentError, match="PDF escaneado"):
        parse_document(stream.getvalue(), "invoice.zip")


def test_xml_extracts_invoice_line_concepts_without_customer_data():
    line = b"""<cac:InvoiceLine><cac:Item>
    <cbc:Description>Consulta  medicina general</cbc:Description>
    <cbc:Name>Servicio medico</cbc:Name></cac:Item></cac:InvoiceLine>"""
    xml = XML.replace(b"</Invoice>", line + b"</Invoice>")
    invoice = parse_document(xml, "invoice.xml")[0]
    assert invoice.descriptions == ("Consulta medicina general", "Servicio medico")
    assert invoice.number == "TEST-001"


def test_unsafe_archive_path_is_rejected():
    stream = BytesIO()
    with ZipFile(stream, "w") as archive:
        archive.writestr("../invoice.xml", XML)
    with pytest.raises(DocumentError, match="ruta insegura"):
        parse_document(stream.getvalue(), "invoice.zip")


def test_xml_entity_expansion_is_rejected():
    with pytest.raises(DocumentError, match="inseguro"):
        parse_document(b'<!DOCTYPE foo [<!ENTITY x "secret">]><foo>&x;</foo>', "bad.xml")


@pytest.mark.parametrize("value", ["1.234,56", "1,234.56", "1234.56"])
def test_pdf_amount_separators(value):
    assert parse_money(value) == Decimal("1234.56")


def test_pdf_text_is_extracted_and_missing_supplier_requires_review():
    writer = PdfWriter()
    page = writer.add_blank_page(width=600, height=800)
    font = DictionaryObject({
        NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/Type1"),
        NameObject("/BaseFont"): NameObject("/Helvetica"),
    })
    page[NameObject("/Resources")] = DictionaryObject({
        NameObject("/Font"): DictionaryObject({NameObject("/F1"): font}),
    })
    content = DecodedStreamObject()
    content.set_data(
        b"BT /F1 12 Tf 30 760 Td (Factura No. PDF-001) Tj "
        b"0 -20 Td (Fecha de expedicion: 2024-01-02) Tj "
        b"0 -20 Td (Total a pagar: COP $1.234,56) Tj ET"
    )
    page[NameObject("/Contents")] = writer._add_object(content)
    stream = BytesIO()
    writer.write(stream)
    candidate = parse_document(stream.getvalue(), "invoice.pdf")[0]
    assert candidate.number == "PDF-001"
    assert candidate.issued == date(2024, 1, 2)
    assert candidate.amount == Decimal("1234.56")
    assert candidate.currency == "COP"
    assert "legal_name" in candidate.missing_fields


# ---------------------------------------------------------------- DIAN container without an invoice


CONTAINER_ONLY = b"""<?xml version="1.0" encoding="UTF-8"?>
<AttachedDocument xmlns="urn:oasis:names:specification:ubl:schema:xsd:AttachedDocument-2"
  xmlns:cbc="urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2"
  xmlns:cac="urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2">
  <cbc:DocumentType>Contenedor de Factura Electronica</cbc:DocumentType>
  <cac:Attachment><cac:ExternalReference><cbc:Description>Factura</cbc:Description></cac:ExternalReference></cac:Attachment>
  <cac:ParentDocumentLineReference><cac:DocumentReference><cbc:DocumentType>ApplicationResponse</cbc:DocumentType>
  <cac:Attachment><cac:ExternalReference><cbc:Description>Validacion</cbc:Description></cac:ExternalReference></cac:Attachment>
  </cac:DocumentReference></cac:ParentDocumentLineReference>
</AttachedDocument>"""


def _container_zip(*members):
    import io as _io
    from zipfile import ZipFile as _Zip

    buffer = _io.BytesIO()
    with _Zip(buffer, "w") as archive:
        for name, data in members:
            archive.writestr(name, data)
    return buffer.getvalue()


def test_a_dian_container_without_invoice_lets_its_pdf_be_read(monkeypatch):
    from mail_invoices import documents

    read = []

    def pdf(data, source, ocr, reading):
        read.append(source)
        return documents.InvoiceCandidate(source, "d", method="pdf_text")

    monkeypatch.setattr(documents, "_pdf_invoice", pdf)
    errors = []
    found = documents.parse_document(
        _container_zip(("ad123.xml", CONTAINER_ONLY), ("ad123.pdf", b"%PDF")), "ad123.zip", None, errors,
    )
    # The PDF has the container's name but the container yielded no invoice: it is read.
    assert [c.source for c in found] == ["ad123.zip:ad123.pdf"] and read == ["ad123.zip:ad123.pdf"]
    assert errors == []  # the container is not an invoice, so it does not block the message


def test_a_dian_container_alone_is_reported():
    from mail_invoices import documents

    with pytest.raises(documents.ContainerWithoutInvoice, match="validación de la DIAN"):
        documents.parse_document(_container_zip(("ad123.xml", CONTAINER_ONLY)), "ad123.zip", None, [])
    with pytest.raises(documents.ContainerWithoutInvoice):
        documents.parse_document(CONTAINER_ONLY, "ad123.xml")


def test_a_pdf_that_breaks_the_reader_needs_manual_review(monkeypatch):
    from mail_invoices import documents

    def broken(stream):
        raise KeyError("/Root")

    monkeypatch.setattr(documents, "PdfReader", broken)
    with pytest.raises(DocumentError, match="PDF ilegible"):
        parse_document(b"%PDF-1.4 roto", "factura.pdf")


# ---------------------------------------------------------------- every refusal of a document


def _text_pdf(*lines: str, pages: int = 1, password: str | None = None) -> bytes:
    """A PDF whose first page prints these lines in Helvetica."""
    writer = PdfWriter()
    for number in range(pages):
        page = writer.add_blank_page(width=600, height=800)
        if number:
            continue
        font = DictionaryObject({
            NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        })
        page[NameObject("/Resources")] = DictionaryObject({
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): font}),
        })
        content = DecodedStreamObject()
        content.set_data(b"BT /F1 12 Tf 30 760 Td " + b" 0 -20 Td ".join(
            b"(" + line.encode("latin-1") + b") Tj" for line in lines
        ) + b" ET")
        page[NameObject("/Contents")] = writer._add_object(content)
    if password:
        writer.encrypt(password)
    stream = BytesIO()
    writer.write(stream)
    return stream.getvalue()


def _zip(*members, compression=8):
    buffer = BytesIO()
    with ZipFile(buffer, "w", compression=compression) as archive:
        for name, data in members:
            archive.writestr(name, data)
    return buffer.getvalue()


class TextOcr:
    def __init__(self, text: str) -> None:
        self.text = text

    def pdf_text(self, data: bytes) -> str:
        return self.text


ATTACHED = """<AttachedDocument xmlns="urn:oasis:names:specification:ubl:schema:xsd:AttachedDocument-2"
xmlns:cbc="urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2">{}</AttachedDocument>"""


def _embedded(xml: bytes) -> str:
    escaped = xml.decode().replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return f"<cbc:Description>{escaped}</cbc:Description>"


def test_an_attached_document_yields_its_only_embedded_invoice():
    data = ATTACHED.format(_embedded(XML)).encode()
    assert parse_document(data, "ad.xml")[0].number == "TEST-001"


@pytest.mark.parametrize("data,error", [
    (ATTACHED.format(_embedded(XML) * 2).encode(), "una sola factura sin ambigüedad"),
    (b"<CreditNote xmlns='urn:oasis:names:specification:ubl:schema:xsd:CreditNote-2'/>", "no es una factura UBL"),
    (XML.replace(b"2024-01-02", b"2024-02-30"), "Fecha o valor inválido"),
    (XML.replace(b">1234.56<", b">mucho<"), "Fecha o valor inválido"),
    (XML.replace(b">1234.56<", b">-5<"), "Valor inválido en el XML de la factura"),
    (XML.replace(b">1234.56<", b">NaN<"), "Valor inválido en el XML de la factura"),
    (b"<Invoice", "inválido o inseguro"),
])
def test_an_xml_that_is_not_one_valid_invoice_is_refused(data, error):
    with pytest.raises(DocumentError, match=error):
        parse_document(data, "factura.xml")


def test_pdf_limits_and_unidentifiable_pdfs_need_manual_review(monkeypatch):
    from mail_invoices import documents

    with pytest.raises(DocumentError, match="cifrado"):
        parse_document(_text_pdf("Factura No. A-1", password="clave"), "factura.pdf")
    with pytest.raises(DocumentError, match="límite de 30 páginas"):
        parse_document(_text_pdf("Factura No. A-1", pages=31), "factura.pdf")
    with pytest.raises(DocumentError, match="no se reconoce como factura"):
        parse_document(_text_pdf("Cuenta de cobro"), "factura.pdf")
    with pytest.raises(DocumentError, match="Fecha de la factura inválida en el PDF"):
        parse_document(_text_pdf("Factura No. A-1", "Fecha de emision: 31/02/2024"), "factura.pdf")
    monkeypatch.setattr(documents, "MAX_PDF_TEXT", 5)
    with pytest.raises(DocumentError, match="texto del PDF supera el límite"):
        parse_document(_text_pdf("Factura No. A-1"), "factura.pdf")


def test_a_pdf_date_in_day_month_year_is_read():
    candidate = parse_document(_text_pdf("Factura No. A-1", "Fecha de emision: 05/01/2024"), "factura.pdf")[0]
    assert candidate.issued == date(2024, 1, 5) and candidate.amount is None


def test_a_scanned_pdf_is_read_by_ocr_and_refused_when_ocr_finds_nothing():
    scanned = _blank_pdf()
    with pytest.raises(DocumentError, match="no tiene texto extraíble"):
        parse_document(scanned, "factura.pdf")
    with pytest.raises(DocumentError, match="El OCR no encontró texto"):
        parse_document(scanned, "factura.pdf", TextOcr("  "))
    candidate = parse_document(scanned, "factura.pdf", TextOcr("Factura No. OCR-7"))[0]
    assert candidate.number == "OCR-7" and candidate.method == "ocr"


@pytest.mark.parametrize("data,name,error", [
    (b"x" * (10 * 1024 * 1024 + 1), "grande.pdf", "10 MB"),
    (b"hola", "factura.docx", "Solo se admiten adjuntos XML, PDF y ZIP"),
    (b"no es un zip", "facturas.zip", "Adjunto ZIP inválido"),
    (_zip(*[(f"f{n}.xml", XML) for n in range(101)]), "facturas.zip", "supera los límites"),
    (_zip(("bomba.xml", b"0" * 300_000)), "facturas.zip", "compresión del ZIP"),
    (_zip(("notas.txt", b"hola")), "facturas.zip", "no contiene facturas admitidas"),
])
def test_every_unsafe_or_empty_attachment_is_refused(data, name, error):
    with pytest.raises(DocumentError, match=error):
        parse_document(data, name)


def test_an_encrypted_or_oversized_zip_member_is_refused():
    data = bytearray(_zip(("factura.xml", XML), compression=0))
    # Mark the member as encrypted in its local and central headers.
    for signature, offset in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):
        start = data.index(signature)
        data[start + offset] |= 1
    with pytest.raises(DocumentError, match="cifrado o demasiado grande"):
        parse_document(bytes(data), "facturas.zip")


def test_zip_folders_and_other_files_are_skipped():
    buffer = BytesIO()
    with ZipFile(buffer, "w") as archive:
        archive.writestr("carpeta/", b"")
        archive.writestr("carpeta/leeme.txt", b"hola")
        archive.writestr("carpeta/factura.xml", XML)
    assert [c.number for c in parse_document(buffer.getvalue(), "facturas.zip")] == ["TEST-001"]


def _damaged_member(data: bytes, name: str) -> bytes:
    """The ZIP with the compressed bytes of one member overwritten; its directory stays valid."""
    with ZipFile(BytesIO(data)) as archive:
        entry = archive.getinfo(name)
    start = entry.header_offset + 30 + len(name)
    return data[:start] + b"\xff" * entry.compress_size + data[start + entry.compress_size:]


def _unknown_compression(data: bytes) -> bytes:
    raw = bytearray(data)
    for signature, offset in ((b"PK\x03\x04", 8), (b"PK\x01\x02", 10)):
        position = raw.find(signature) + offset
        raw[position:position + 2] = (99).to_bytes(2, "little")
    return bytes(raw)


def test_a_damaged_zip_member_is_reported_without_losing_the_valid_invoice():
    data = _damaged_member(_zip(("a.xml", XML), ("otro.pdf", b"%PDF " + b"x" * 300)), "otro.pdf")
    errors = []
    [invoice] = parse_document(data, "f.zip", member_errors=errors)
    assert invoice.method == "xml"
    assert [source for source, _ in errors] == ["f.zip:otro.pdf"] and "dañado" in errors[0][1]


@pytest.mark.parametrize("data", [
    _unknown_compression(_zip(("a.xml", XML))), _zip(("a.xml", XML), compression=12), _zip(("a.xml", XML), compression=14),
])
def test_a_zip_compression_whose_expansion_cannot_be_bounded_is_never_expanded(data):
    with pytest.raises(DocumentError, match="Compresión no admitida"):
        parse_document(data, "f.zip")


@pytest.mark.parametrize("failure", [NotImplementedError, AttributeError, RecursionError])
def test_a_pdf_that_fails_outside_the_pypdf_errors_needs_manual_review(monkeypatch, failure):
    def broken(*args, **kwargs):
        raise failure("synthetic")

    monkeypatch.setattr("mail_invoices.documents.PdfReader", broken)
    with pytest.raises(DocumentError, match="PDF ilegible"):
        parse_document(b"%PDF", "f.pdf")


def test_a_damaged_pdf_next_to_a_valid_xml_has_no_preview(tmp_path):
    from mail_invoices.batch_review import prepare_pdf_preview

    data = _damaged_member(_zip(("a.xml", XML), ("a.pdf", b"%PDF " + b"x" * 300)), "a.pdf")
    (tmp_path / "f.zip").write_bytes(data)
    assert prepare_pdf_preview(tmp_path, "f.zip:a.xml") is None


def test_the_pdfs_of_one_message_share_the_time_to_read_them(tmp_path, monkeypatch):
    from tests.hostile_pdf import endless_pdf
    from mail_invoices import classification
    from mail_invoices.classification import review_items

    monkeypatch.setattr(classification, "PDF_SECONDS", 1.0)
    (tmp_path / "a.xml").write_bytes(XML)
    (tmp_path / "f.zip").write_bytes(_zip(("1.pdf", endless_pdf()), ("2.pdf", endless_pdf())))
    (tmp_path / "z.pdf").write_bytes(_text_pdf("Factura No. A-1"))
    errors: list[str] = []
    items = review_items([tmp_path / name for name in ("a.xml", "f.zip", "z.pdf")], "Facturas", None, None, errors, [])
    assert [item.candidate.number for item in items] == ["TEST-001"]
    assert len(errors) == 2 and all("tardó demasiado" in error for error in errors)
    # The next message gets its own time.
    errors.clear()
    assert review_items([tmp_path / "z.pdf"], "Facturas", None, None, errors, []) and not errors
