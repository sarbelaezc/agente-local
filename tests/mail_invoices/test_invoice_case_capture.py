"""Capture of invoice evaluation cases from filed messages and the workbook, all fictitious."""
from __future__ import annotations

from datetime import date
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

import pytest
from openpyxl import Workbook
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from mail_invoices.case_capture import _pdfs, capture_cases, expected_fields
from mail_invoices.mailbox import InboxCandidate, MailFolder, MessageDetail
from mail_invoices.model_cases import FieldCase, FolderCase, load_cases, real_dir
from mail_invoices.settings import MailSettings
from mail_invoices.workbook import RegisteredRow

XML = b"""<Invoice xmlns="urn:oasis:names:specification:ubl:schema:xsd:Invoice-2"
xmlns:cbc="urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2"
xmlns:cac="urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2">
<cbc:ID>TEST-001</cbc:ID><cbc:IssueDate>2026-01-02</cbc:IssueDate>
<cac:AccountingSupplierParty><cac:Party><cac:PartyLegalEntity>
<cbc:RegistrationName>Example supplier SAS</cbc:RegistrationName>
</cac:PartyLegalEntity></cac:Party></cac:AccountingSupplierParty>
<cac:LegalMonetaryTotal><cbc:PayableAmount currencyID="COP">1234.56</cbc:PayableAmount>
</cac:LegalMonetaryTotal></Invoice>"""


def text_pdf(*lines: str) -> bytes:
    writer = PdfWriter()
    page = writer.add_blank_page(width=600, height=800)
    font = DictionaryObject({
        NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"),
        NameObject("/BaseFont"): NameObject("/Helvetica"),
    })
    page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})})
    content = DecodedStreamObject()
    commands = " ".join(f"0 -20 Td ({line}) Tj" for line in lines)
    content.set_data(f"BT /F1 12 Tf 30 780 Td {commands} ET".encode("latin-1"))
    page[NameObject("/Contents")] = writer._add_object(content)
    stream = BytesIO()
    writer.write(stream)
    return stream.getvalue()


def zipped(**members: bytes) -> bytes:
    stream = BytesIO()
    with ZipFile(stream, "w") as archive:
        for name, data in members.items():
            archive.writestr(name.replace("_", "."), data)
    return stream.getvalue()


RENDERING = text_pdf(
    "Factura No. TEST-001", "Example supplier SAS", "Fecha de emision: 2026-01-02", "Total a pagar: COP $1.234,56",
)
LEGACY = text_pdf("Factura de venta 77", "Antigua SAS", "Fecha de emision: 2025-05-06", "Total a pagar: $50.000")
UNKNOWN = text_pdf("Factura No. OTRA-9", "Desconocida SAS", "Total a pagar: $10")


class FakeMailbox:
    """Two filed folders; records what is listed and never moves anything."""

    def __init__(self) -> None:
        self.messages = {
            "m1": ("Salud", "facturas@proveedor.example", {"factura_zip": zipped(invoice_xml=XML, invoice_pdf=RENDERING)}),
            "m2": ("Hogar", "cobros@antigua.example", {
                "antigua.pdf": LEGACY, "otra.pdf": UNKNOWN, "aviso.pdf": text_pdf("Recibo de caja"),
                "roto.zip": b"no es zip", "notas.zip": zipped(leeme_txt=b"hola"),
            }),
            "m3": ("Hogar", "promo@spam.example", {"antigua.pdf": LEGACY}),
            "m4": ("Hogar", "vacio@antigua.example", {}),
        }
        self.listed: list[tuple[str, int, date, int]] = []

    def folders(self):
        return [MailFolder("Hogar", "Hogar", "id-hogar"), MailFolder("Salud", "Salud", "id-salud")]

    def folder_messages(self, folder, days, today, limit):
        self.listed.append((folder.path, days, today, limit))
        return [
            InboxCandidate(identifier, sender, "Factura", None, "", False)
            for identifier, (path, sender, _) in self.messages.items() if path == folder.path
        ]

    def message(self, identifier):
        _, sender, _ = self.messages[identifier]
        return MessageDetail(identifier, sender, f"Factura {identifier}", "Adjuntamos la factura.", "x")

    def download_attachments(self, identifier, target_dir: Path):
        target_dir.mkdir(parents=True)
        paths = []
        for name, data in self.messages[identifier][2].items():
            path = target_dir / name.replace("_", ".")
            path.write_bytes(data)
            paths.append(path)
        return paths, []


def settings(tmp_path) -> MailSettings:
    path = tmp_path / "facturas.xlsx"
    book = Workbook()
    sheet = book.active
    sheet.title = "Hoja1"
    for column, header in enumerate(("Empresa", "Razón Social", "Fecha", "Valor", "Número de factura"), 2):
        sheet.cell(2, column, header)
    rows = (
        ("Salud", "Example supplier SAS", date(2026, 1, 2), 1234.56, "TEST-001"),
        ("Hogar", "Antigua SAS", date(2025, 5, 6), 50000, None),
    )
    for row, values in enumerate(rows, 3):
        for column, value in enumerate(values, 2):
            sheet.cell(row, column, value)
    book.save(path)
    return MailSettings(
        "x", path, tmp_path / "copias", "Hoja1", excluded_senders=("@spam.example",),
        attachments_dir=tmp_path / "adjuntos",
    )


def test_capture_writes_folder_and_field_cases_without_keeping_attachments(tmp_path):
    config, mailbox = settings(tmp_path), FakeMailbox()
    workbook = config.workbook.read_bytes()
    summary = capture_cases(config, mailbox, tmp_path / "datos", date(2026, 12, 9), None)
    assert (summary.folders, summary.messages, summary.folder_cases, summary.field_cases) == (2, 3, 2, 2)
    assert (summary.unmatched, summary.existing) == (1, 0)
    assert mailbox.listed == [("Hogar", 365, date(2026, 12, 9), 20), ("Salud", 365, date(2026, 12, 9), 20)]
    cases = load_cases(real_dir(tmp_path / "datos"))
    folders = {case.expected for case in cases if isinstance(case, FolderCase)}
    fields = sorted((case.expected for case in cases if isinstance(case, FieldCase)), key=len)
    assert folders == {"Hogar", "Salud"}
    assert fields == [
        {"legal_name": "Antigua SAS", "issued": "2025-05-06", "amount": "50000"},
        {"number": "TEST-001", "legal_name": "Example supplier SAS", "issued": "2026-01-02",
         "amount": "1234.56", "currency": "COP"},
    ]
    salud = next(case for case in cases if isinstance(case, FolderCase) and case.expected == "Salud")
    # As a batch sends it: an invoice read from its XML sends no document text.
    assert salud.message.supplier == "Example supplier SAS" and salud.message.invoices[0]["evidence"] == ""
    assert salud.folders == ("Hogar", "Salud")
    assert config.workbook.read_bytes() == workbook
    assert not any(config.attachments_dir.iterdir())
    again = capture_cases(config, FakeMailbox(), tmp_path / "datos", date(2026, 12, 9), None)
    assert (again.folder_cases, again.field_cases, again.existing) == (0, 0, 4)


def _damaged_zip() -> bytes:
    """A ZIP whose PDF member's compressed data is corrupt."""
    stream = BytesIO()
    with ZipFile(stream, "w", ZIP_DEFLATED) as archive:
        archive.writestr("factura.pdf", b"%PDF-1.4 " + b"texto " * 200)
    data = bytearray(stream.getvalue())
    start = data.index(b"factura.pdf") + len("factura.pdf")
    data[start:start + 20] = b"\xff" * 20
    return bytes(data)


@pytest.mark.parametrize("data", [
    zipped(**{f"f{index}_pdf": b"x" for index in range(101)}),  # more entries than a batch admits
    zipped(**{"../fuera_pdf": b"x"}),  # unsafe path
    _damaged_zip(),
    b"no es zip",
])
def test_a_zip_a_batch_would_refuse_or_cannot_read_gives_no_pdf(tmp_path, data):
    path = tmp_path / "adjunto.zip"
    path.write_bytes(data)
    assert list(_pdfs([path])) == []


def test_only_the_pdfs_of_a_zip_within_the_limits_are_read(tmp_path, monkeypatch):
    path = tmp_path / "adjunto.zip"
    path.write_bytes(zipped(factura_pdf=b"%PDF", factura_xml=XML))
    loose = tmp_path / "suelta.pdf"
    loose.write_bytes(b"%PDF suelto")
    assert list(_pdfs([path, loose])) == [("adjunto.zip:factura.pdf", b"%PDF"), ("suelta.pdf", b"%PDF suelto")]
    monkeypatch.setattr("mail_invoices.case_capture.MAX_FILE_BYTES", 3)
    assert list(_pdfs([path, loose])) == []


def test_a_folder_case_keeps_only_what_the_model_reads(tmp_path):
    config, mailbox = settings(tmp_path), FakeMailbox()
    long_text = "Factura No. TEST-001 Example supplier SAS " + "relleno " * 400
    mailbox.messages = {"m1": ("Salud", "f@proveedor.example", {"factura.pdf": text_pdf(long_text[:200])})}
    mailbox.message = lambda identifier: MessageDetail(identifier, "f@proveedor.example", "Factura", "cuerpo " * 2000, "x")
    capture_cases(config, mailbox, tmp_path / "datos", date(2026, 12, 9), None)
    [case] = [case for case in load_cases(real_dir(tmp_path / "datos")) if isinstance(case, FolderCase)]
    assert len(case.message.body) == 6000 and all(len(item["evidence"]) <= 1000 for item in case.message.invoices)


def test_expected_fields_need_one_matching_invoice():
    text = "Factura No. TEST-001 Example supplier SAS 2026-01-02 Total 1.234,56"
    row = RegisteredRow("Example supplier SAS", date(2026, 1, 2), Decimal("1234.56"), "TEST-001")
    assert expected_fields(text, [row, row]) == {
        "number": "TEST-001", "legal_name": "Example supplier SAS", "issued": "2026-01-02", "amount": "1234.56",
    }
    other = RegisteredRow("Example supplier SAS", date(2026, 1, 2), Decimal("99"), "TEST-001")
    assert expected_fields(text, [row, other]) is None
    assert expected_fields(text, [RegisteredRow("Example supplier SAS", date(2026, 1, 2), Decimal("1"), "OTRA-2")]) is None
