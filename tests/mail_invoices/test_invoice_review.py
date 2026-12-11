from datetime import date
from decimal import Decimal

import pytest
from openpyxl import Workbook

from mail_invoices.documents import InvoiceCandidate
from mail_invoices.workflow import _prefer_xml_candidates
from mail_invoices.review import (
    ReviewItem,
    reviewed_invoice_from_fields,
    suggested_company,
)
from mail_invoices.settings import load_settings
from mail_invoices.workbook import InvoiceWorkbook


def test_review_fields_are_converted_and_validated():
    invoice = reviewed_invoice_from_fields(review_fields())
    assert invoice.issued == date(2026, 10, 27)
    assert invoice.amount == Decimal("50900.00")
    assert invoice.currency == "COP"


def review_fields():
    return {
        "company": "Mercado",
        "legal_name": "Proveedor SAS",
        "issued": "2026-10-27",
        "amount": "50.900,00",
        "number": "FH4640622",
        "currency": "cop",
    }


def test_review_fields_reject_unsupported_currency():
    fields = review_fields()
    fields["currency"] = "USD"
    with pytest.raises(ValueError, match="valores confirmados en COP"):
        reviewed_invoice_from_fields(fields)


def test_zip_pdf_duplicate_prefers_xml_candidate():
    pdf = ReviewItem(
        InvoiceCandidate(
            source="tmp/invoice.zip:invoice.pdf",
            digest="pdf",
            number="FE-123",
            method="pdf_text",
        ),
        "message",
    )
    xml = ReviewItem(
        InvoiceCandidate(
            source="tmp/invoice.zip:invoice.xml",
            digest="xml",
            number="FE-123",
            method="xml",
        ),
        "message",
    )
    other = ReviewItem(
        InvoiceCandidate(
            source="tmp/other.zip:other.xml",
            digest="other",
            number="FE-456",
            method="xml",
        ),
        "message",
    )
    assert _prefer_xml_candidates([pdf, xml, other], []) == [xml, other]
    # A second XML of the same invoice never replaces the first.
    assert _prefer_xml_candidates([xml, xml], []) == [xml]


def _zip_item(method: str, entry: str, **fields) -> ReviewItem:
    values = {"number": "FE-1", "legal_name": "Proveedor SAS", "amount": Decimal("100"), **fields}
    return ReviewItem(InvoiceCandidate(f"m/a.zip:{entry}", entry, method=method, **values), "asunto")


@pytest.mark.parametrize("change", [
    {"amount": Decimal("900")}, {"amount": Decimal(0)}, {"legal_name": "Otro SAS"}, {"issued": date(2026, 2, 1)},
])
def test_two_invoices_of_a_zip_with_one_number_are_both_shown(change):
    first = _zip_item("xml", "a.xml", issued=date(2026, 1, 1))
    second = _zip_item("xml", "b.xml", **{"issued": date(2026, 1, 1), **change})
    warnings = []
    assert _prefer_xml_candidates([first, second], warnings) == [first, second]
    assert warnings == []


def test_a_pdf_that_disagrees_with_its_xml_is_left_out_with_a_warning():
    xml, pdf = _zip_item("xml", "a.xml"), _zip_item("pdf_text", "b.pdf", amount=Decimal("900"))
    warnings = []
    assert _prefer_xml_candidates([pdf, xml], warnings) == [xml]
    assert "FE-1" in warnings[0]
    # The same values, or fields the PDF does not give, are the same invoice.
    silent = []
    same = _zip_item("pdf_text", "c.pdf", legal_name="PROVEEDOR S.A.S.", amount=None)
    assert _prefer_xml_candidates([xml, same], silent) == [xml] and silent == []


def test_company_suggestions_use_only_unanimous_history(tmp_path):
    path = tmp_path / "synthetic.xlsx"
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Hoja1"
    for column, header in enumerate(["Empresa", "Raz\u00f3n Social", "Fecha", "Valor"], 2):
        sheet.cell(2, column, header)
    rows = [
        ("Mercado", "Proveedor  SAS"),
        ("Mercado", "proveedor sas"),
        ("Salud", "Clinica SAS"),
        ("Hogar", "Clinica SAS"),
        (None, "Sin Empresa SAS"),
    ]
    for row, (company, legal_name) in enumerate(rows, 3):
        sheet.cell(row, 2, company)
        sheet.cell(row, 3, legal_name)
    workbook.save(path)
    workbook.close()
    original = path.read_bytes()

    suggestions = InvoiceWorkbook(path, tmp_path / "backups").company_suggestions()

    assert suggested_company(suggestions, "PROVEEDOR SAS") == "Mercado"
    assert suggested_company(suggestions, "Clinica SAS") == "Clinica SAS"
    assert suggested_company(suggestions, "Sin Empresa SAS") == "Sin Empresa SAS"
    assert suggested_company(suggestions, "  ") == ""
    assert path.read_bytes() == original


def test_approver_is_loaded_from_config(tmp_path):
    config = tmp_path / "config.yaml"
    config.write_text(
        "microsoft: {client_id: 11111111-2222-3333-4444-555555555555}\n"
        "invoices:\n"
        "  workbook: book.xlsx\n"
        "  backup_dir: backups\n"
        "  approver: '  Persona   Aprobadora '\n",
        encoding="utf-8",
    )
    assert load_settings(config).approver == "Persona Aprobadora"
