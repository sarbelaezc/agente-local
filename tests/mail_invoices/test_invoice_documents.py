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

from mail_invoices.documents import DocumentError, parse_document, parse_money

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


def test_zip_extra_pdf_without_xml_pair_is_still_parsed():
    stream = BytesIO()
    with ZipFile(stream, "w") as archive:
        archive.writestr("invoice.xml", XML)
        archive.writestr("invoice.pdf", _blank_pdf())
        archive.writestr("other.pdf", _blank_pdf())
    with pytest.raises(DocumentError, match="Scanned PDF"):
        parse_document(stream.getvalue(), "invoice.zip")


def test_zip_unpaired_pdf_is_parsed_even_when_counts_match():
    stream = BytesIO()
    with ZipFile(stream, "w") as archive:
        archive.writestr("invoice.xml", XML)
        archive.writestr("other.pdf", _blank_pdf())
    with pytest.raises(DocumentError, match="Scanned PDF"):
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
    assert "Scanned PDF" in errors[0][1]

    stream = BytesIO()
    with ZipFile(stream, "w") as archive:
        archive.writestr("other.pdf", _blank_pdf())
    with pytest.raises(DocumentError, match="Scanned PDF"):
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
    with pytest.raises(DocumentError, match="Scanned PDF"):
        parse_document(stream.getvalue(), "invoice.zip")

    stream = BytesIO()
    with ZipFile(stream, "w") as archive:
        archive.writestr("ad0900.xml", XML)
        archive.writestr("otros/ad0900.pdf", _blank_pdf())
    with pytest.raises(DocumentError, match="Scanned PDF"):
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
    with pytest.raises(DocumentError, match="unsafe path"):
        parse_document(stream.getvalue(), "invoice.zip")


def test_xml_entity_expansion_is_rejected():
    with pytest.raises(DocumentError, match="unsafe"):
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

    def pdf(data, source, ocr):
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

    with pytest.raises(documents.ContainerWithoutInvoice, match="DIAN validation"):
        documents.parse_document(_container_zip(("ad123.xml", CONTAINER_ONLY)), "ad123.zip", None, [])
    with pytest.raises(documents.ContainerWithoutInvoice):
        documents.parse_document(CONTAINER_ONLY, "ad123.xml")


def test_a_pdf_that_breaks_the_reader_needs_manual_review(monkeypatch):
    from mail_invoices import documents

    def broken(stream):
        raise KeyError("/Root")

    monkeypatch.setattr(documents, "PdfReader", broken)
    with pytest.raises(DocumentError, match="Unreadable PDF"):
        parse_document(b"%PDF-1.4 roto", "factura.pdf")
