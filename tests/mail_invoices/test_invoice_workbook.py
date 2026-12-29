from datetime import date, datetime
from decimal import Decimal

import pytest
from openpyxl import Workbook, load_workbook

from mail_invoices.workbook import InvoiceWorkbook, ReviewedInvoice, WorkbookError


@pytest.fixture
def store(tmp_path):
    path = tmp_path / "invoices.xlsx"
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Hoja1"
    for column, header in enumerate(["Empresa", "Raz\u00f3n Social", "Fecha", "Valor"], 2):
        sheet.cell(2, column, header)
    sheet["A1"] = "=1+2"
    workbook.save(path)
    return InvoiceWorkbook(path, tmp_path / "backups")


def invoice(**changes):
    values = dict(
        company="Example", legal_name="Example SAS", issued=date(2024, 1, 2),
        amount=Decimal("1234.56"), number="TEST-001", currency="COP",
    )
    values.update(changes)
    return ReviewedInvoice(**values)


def test_approved_commit_adds_number_column_and_preserves_existing_cells(store):
    result = store.record([invoice()])
    assert result[0].inserted
    workbook = load_workbook(store.path)
    sheet = workbook["Hoja1"]
    assert sheet["F2"].value == "N\u00famero de factura"
    assert sheet["F3"].value == "TEST-001"
    assert sheet["A1"].value == "=1+2"
    assert sheet["D3"].value == datetime(2024, 1, 2)
    assert len(list(store.backup_dir.glob("*.xlsx"))) == 1
    workbook.close()


@pytest.mark.parametrize(("before", "after"), [
    ("B2:E3", "B2:F4"),  # Excel would sort it without the number column
    ("A2:G9", "A2:G9"),  # it already covers every invoice
    ("B3:E3", "B3:E3"),  # not a filter over the invoice headers
    (None, None),
])
def test_the_filter_always_covers_whole_invoice_rows(store, before, after):
    store.record([invoice()])

    def with_filter(sheet):
        sheet.auto_filter.ref = before
        if before:
            sheet.auto_filter.add_filter_column(2, ["2024"])
            sheet.auto_filter.add_sort_condition("D3:D3")

    _edit(store, lambda wb: with_filter(wb["Hoja1"]))
    store.record([invoice(number="TEST-002")])
    workbook = load_workbook(store.path)
    saved = workbook["Hoja1"].auto_filter
    assert saved.ref == after
    assert len(saved.filterColumn) == (1 if before else 0)  # the person's criteria stay
    assert (saved.sortState is None) == (before in (None, "B2:E3"))
    workbook.close()


def test_registered_rows_are_read_without_changing_the_workbook(store):
    from mail_invoices.workbook import RegisteredRow

    store.record([invoice()])
    workbook = load_workbook(store.path)
    sheet = workbook["Hoja1"]
    for values in (
        ("Old", "  Antigua   SAS ", date(2023, 5, 6), 50, None),  # an older row without a number
        ("Old", "Sin valor SAS", date(2023, 5, 6), "cincuenta", None),
        ("Old", "Sin fecha SAS", None, 50, None),
        ("Old", None, date(2023, 5, 6), 50, None),
        ("Old", "Booleano SAS", date(2023, 5, 6), True, None),
    ):
        sheet.append((None, *values))
    workbook.save(store.path)
    workbook.close()
    before = store.path.read_bytes()
    assert store.registered_rows() == [
        RegisteredRow("Example SAS", date(2024, 1, 2), Decimal("1234.56"), "TEST-001"),
        RegisteredRow("Antigua SAS", date(2023, 5, 6), Decimal("50"), ""),
    ]
    assert store.path.read_bytes() == before


def test_commit_keeps_only_the_five_newest_backups_of_this_workbook(store):
    store.backup_dir.mkdir()
    for day in range(1, 8):
        (store.backup_dir / f"invoices-2020010{day}-120000-000000.xlsx").write_bytes(b"old")
    others = [store.backup_dir / "otro-20200101-120000-000000.xlsx", store.backup_dir / "notas.txt"]
    for path in others:
        path.write_bytes(b"keep")
    before = store.path.read_bytes()
    store.record([invoice()])
    kept = sorted(path.name for path in store.backup_dir.glob("invoices-*.xlsx"))
    assert len(kept) == 5
    assert kept[:4] == [f"invoices-2020010{day}-120000-000000.xlsx" for day in range(4, 8)]
    assert (store.backup_dir / kept[-1]).read_bytes() == before  # the new copy is the workbook before this write
    assert all(path.read_bytes() == b"keep" for path in others)


def test_number_plus_supplier_prevents_duplicate_rows(store):
    store.record([invoice()])
    result = store.record([invoice()])
    assert not result[0].inserted
    assert result[0].row == 3
    assert store.record([invoice(legal_name="Another SAS")])[0].row == 4


def test_conflicting_duplicate_does_not_modify_the_workbook(store):
    store.record([invoice()])
    original = store.path.read_bytes()
    with pytest.raises(WorkbookError, match="fecha o valor no"):
        store.record([invoice(amount=Decimal("12"))])
    assert store.path.read_bytes() == original


def test_legacy_match_requires_explicit_review(store):
    workbook = load_workbook(store.path)
    sheet = workbook["Hoja1"]
    sheet.append([None, "Example", "Example SAS", date(2024, 1, 2), 1234.56])
    workbook.save(store.path)
    workbook.close()
    with pytest.raises(WorkbookError, match="Posible duplicado histórico"):
        store.record([invoice()])
    result = store.record([invoice(legacy_row=3)])
    assert result[0].row == 3 and not result[0].inserted


def test_spreadsheet_formula_injection_is_stored_as_text(store):
    store.record([invoice(company="=HYPERLINK(\"https://invalid\")", number="=123")])
    workbook = load_workbook(store.path)
    assert workbook["Hoja1"]["B3"].data_type == "s"
    assert workbook["Hoja1"]["F3"].data_type == "s"
    workbook.close()


def test_other_currencies_are_not_silently_mixed_in_valor(store):
    with pytest.raises(WorkbookError, match="COP"):
        store.record([invoice(currency="USD")])


@pytest.mark.parametrize("number_format", [
    '_-"$"* #,##0.00_-;\\-"$"* #,##0.00_-;_-"$"* "-"??_-;_-@_-',
    '"$" #,##0', "#,##0.000", "General",
])
def test_new_amounts_keep_previous_numeric_row_format_across_batch(store, number_format):
    workbook = load_workbook(store.path)
    sheet = workbook["Hoja1"]
    sheet["E3"] = 42
    sheet["E3"].number_format = number_format
    sheet["B4"] = "Blank amount"
    sheet["E4"].number_format = "0%"
    workbook.save(store.path)
    workbook.close()
    store.record([invoice(), invoice(number="TEST-002", amount=Decimal("55"))])
    workbook = load_workbook(store.path)
    try:
        sheet = workbook["Hoja1"]
        assert sheet["E3"].number_format == number_format
        assert sheet["E4"].number_format == "0%"
        assert sheet["E5"].number_format == number_format
        assert sheet["E6"].number_format == number_format
        assert sheet["E5"].value == 1234.56
        assert sheet["E6"].value == 55
    finally:
        workbook.close()


def test_empty_workbook_uses_default_numeric_format(store):
    store.record([invoice()])
    workbook = load_workbook(store.path)
    try:
        assert workbook["Hoja1"]["E3"].number_format == "#,##0.00"
    finally:
        workbook.close()


def test_existing_invoice_cannot_silently_ignore_approved_company(store):
    store.record([invoice()])
    before = store.path.read_bytes()
    with pytest.raises(WorkbookError, match="empresa"):
        store.record([invoice(company="Different company")])
    assert store.path.read_bytes() == before


def test_registration_verifies_company_when_supplied(store):
    store.record([invoice()])
    fields = ("TEST-001", "Example SAS", date(2024, 1, 2), Decimal("1234.56"), "COP")
    assert store.registration_status(*fields, company="Different") == "conflict"
    assert store.registration_status(*fields, company=" example ") == "registered"
    assert store.registration_status(*fields) == "registered"


def test_historical_link_cannot_ignore_approved_company(store):
    workbook = load_workbook(store.path)
    sheet = workbook["Hoja1"]
    sheet.append([None, "Historical company", "Example SAS", date(2024, 1, 2), 1234.56])
    workbook.save(store.path)
    workbook.close()
    before = store.path.read_bytes()
    with pytest.raises(WorkbookError, match="empresa"):
        store.record([invoice(legacy_row=3)])
    assert store.path.read_bytes() == before


def test_a_text_amount_in_a_matching_row_stops_with_a_workbook_error(store):
    workbook = load_workbook(store.path)
    workbook["Hoja1"].append([None, "Example", "Example SAS", datetime(2024, 1, 2), "Pendiente"])
    workbook.save(store.path)
    before = store.path.read_bytes()
    for read in (
        lambda: store.legacy_matches(invoice()),
        lambda: store.registration_status("TEST-001", "Example SAS", date(2024, 1, 2), Decimal("1234.56"), "COP"),
        lambda: store.record([invoice()]),
    ):
        with pytest.raises(WorkbookError, match="valor no numérico"):
            read()
    assert store.path.read_bytes() == before


# ---------------------------------------------------------------- every refusal of the workbook


@pytest.mark.parametrize("changes,error", [
    ({"company": " "}, "texto válido"),
    ({"number": "A\tB"}, "texto válido"),
    ({"legal_name": "x" * 501}, "texto válido"),
    ({"amount": Decimal("0")}, "positivo y finito"),
    ({"amount": Decimal("NaN")}, "positivo y finito"),
    ({"amount": Decimal("1.234")}, "más de dos decimales"),
    ({"issued": None}, "fecha de emisión"),
])
def test_an_invalid_reviewed_invoice_is_refused_before_opening_the_workbook(store, changes, error):
    before = store.path.read_bytes()
    with pytest.raises(WorkbookError, match=error):
        store.record([invoice(**changes)])
    assert store.path.read_bytes() == before


def _edit(store, change):
    workbook = load_workbook(store.path)
    change(workbook)
    workbook.save(store.path)


@pytest.mark.parametrize("change,error", [
    (lambda wb: setattr(wb["Hoja1"], "title", "Otra"), "No existe la hoja"),
    (lambda wb: wb["Hoja1"].cell(2, 3, "Proveedor"), "encabezados del libro no coinciden"),
    (lambda wb: wb["Hoja1"].cell(2, 6, "Notas"), "La columna F está ocupada"),
    (lambda wb: wb["Hoja1"].cell(5, 6, "dato"), "La columna F tiene datos"),
])
def test_a_workbook_with_another_layout_is_never_written(store, change, error):
    _edit(store, change)
    before = store.path.read_bytes()
    with pytest.raises(WorkbookError, match=error):
        store.record([invoice()])
    assert store.path.read_bytes() == before


def test_a_chartsheet_with_the_configured_name_is_refused(store):
    def chart(workbook):
        from openpyxl.chart import BarChart

        workbook["Hoja1"].title = "Datos"
        workbook.create_chartsheet("Hoja1").add_chart(BarChart())
    _edit(store, chart)
    with pytest.raises(WorkbookError, match="no es una hoja de cálculo"):
        store.record([invoice()])


def test_only_a_reviewed_xlsx_with_invoices_is_written(store, tmp_path):
    with pytest.raises(WorkbookError, match="No hay facturas aprobadas"):
        store.record([])
    other = InvoiceWorkbook(tmp_path / "facturas.xlsm", store.backup_dir)
    with pytest.raises(WorkbookError, match="XLSX"):
        other.record([invoice()])


def test_registration_status_reads_incomplete_conflicting_and_dated_rows(store):
    assert store.registration_status("TEST-001", "Example SAS", date(2024, 1, 2), Decimal("1"), "USD") == "incomplete"
    assert store.registration_status("", "Example SAS", date(2024, 1, 2), Decimal("1"), "COP") == "incomplete"

    def duplicated(workbook):
        sheet = workbook["Hoja1"]
        sheet.cell(2, 6, "Número de factura")
        for row in (3, 4):
            for column, value in enumerate(["Example", "Example SAS", date(2024, 1, 2), 1234.56, "TEST-001"], 2):
                sheet.cell(row, column, value)
    _edit(store, duplicated)
    status = store.registration_status("TEST-001", "Example SAS", date(2024, 1, 2), Decimal("1234.56"), "COP")
    assert status == "conflict"
    with pytest.raises(WorkbookError, match="repetido"):
        store.record([invoice()])


def test_a_date_cell_without_time_matches_and_an_empty_amount_does_not(store):
    def rows(workbook):
        sheet = workbook["Hoja1"]
        sheet.append([None, "Example", "Example SAS", date(2024, 1, 2), None])
    _edit(store, rows)
    assert store.legacy_matches(invoice()) == ()


def test_a_historical_row_that_changed_since_the_review_is_not_linked(store):
    with pytest.raises(WorkbookError, match="ya no coincide"):
        store.record([invoice(legacy_row=3)])


def _broken_save(monkeypatch, change):
    """Make the saved copy differ from what was approved, as a damaged save would."""
    from mail_invoices import workbook as module

    original = module.load_workbook
    calls = []

    def load(path, *args, **kwargs):
        book = original(path, *args, **kwargs)
        calls.append(path)
        if len(calls) == 2:  # the verification reads the temporary copy
            change(book["Hoja1"])
        return book
    monkeypatch.setattr(module, "load_workbook", load)


@pytest.mark.parametrize("change,error", [
    (lambda sheet: sheet.cell(2, 2, "Otra"), "encabezados del libro no coinciden"),
    (lambda sheet: setattr(sheet["A1"], "value", "cambiado"), "cambió un valor existente"),
    (lambda sheet: sheet.cell(3, 6, "OTRO"), "factura aprobada"),
    (lambda sheet: sheet.cell(3, 2, "Otra empresa"), "empresa aprobada"),
    (lambda sheet: setattr(sheet.cell(3, 5), "number_format", "0"), "formato del valor"),
])
def test_a_save_that_does_not_verify_leaves_the_workbook_untouched(store, monkeypatch, change, error):
    _broken_save(monkeypatch, change)
    before = store.path.read_bytes()
    with pytest.raises(WorkbookError, match=error):
        store.record([invoice()])
    assert store.path.read_bytes() == before
    assert not list(store.path.parent.glob(".invoices-*.xlsx"))  # the temporary copy is removed


def test_a_workbook_changed_during_the_review_is_not_overwritten(store, monkeypatch):
    from mail_invoices import workbook as module

    original = module.InvoiceWorkbook._sheet
    seen = []

    def sheet(self, workbook):
        seen.append(1)
        if len(seen) == 2:  # after saving the copy, someone edits the workbook in Excel
            store.path.write_bytes(store.path.read_bytes() + b"\0")
        return original(self, workbook)
    monkeypatch.setattr(module.InvoiceWorkbook, "_sheet", sheet)
    with pytest.raises(WorkbookError, match="cambió durante la revisión"):
        store.record([invoice()])


def test_a_backup_that_does_not_match_stops_before_overwriting(store, monkeypatch):
    from mail_invoices import workbook as module

    monkeypatch.setattr(module.shutil, "copy2", lambda source, target: target.write_bytes(b"incompleta"))
    before = store.path.read_bytes()
    with pytest.raises(WorkbookError, match="verificación de la copia"):
        store.record([invoice()])
    assert store.path.read_bytes() == before


def test_an_old_backup_that_cannot_be_deleted_is_kept(store, monkeypatch):
    from pathlib import Path

    store.backup_dir.mkdir()
    for day in range(1, 8):
        (store.backup_dir / f"invoices-2020010{day}-120000-000000.xlsx").write_bytes(b"old")
    original = Path.unlink

    def unlink(self, *args, **kwargs):
        if self.name.startswith("invoices-20200101"):
            raise PermissionError("abierto")
        return original(self, *args, **kwargs)
    monkeypatch.setattr(Path, "unlink", unlink)
    store.record([invoice()])
    assert (store.backup_dir / "invoices-20200101-120000-000000.xlsx").exists()


def test_the_same_invoice_twice_in_one_batch_is_written_once(store):
    results = store.record([invoice(), invoice()])
    assert [result.inserted for result in results] == [True, False]
    assert results[0].row == results[1].row


def test_a_damaged_workbook_is_a_workbook_error(store):
    store.path.write_bytes(b"no es un libro")
    for read in (lambda: store.company_suggestions(), lambda: store.record([invoice()])):
        with pytest.raises(WorkbookError, match="dañado"):
            read()


@pytest.mark.parametrize(
    ("number", "issued", "amount", "expected"),
    [
        ("TEST-1", date(2026, 10, 31), Decimal("100"), "registered"),
        ("TEST-1", date(2026, 10, 31), Decimal("200"), "conflict"),
        ("NEW", date(2026, 10, 31), Decimal("100"), "historical_review"),
        ("NEW", date(2026, 10, 30), Decimal("100"), "not_registered"),
        ("", date(2026, 10, 31), Decimal("100"), "incomplete"),
    ],
)
def test_registration_checks_are_readonly(tmp_path, number, issued, amount, expected):
    path = tmp_path / "synthetic.xlsx"
    book = Workbook()
    sheet = book.active
    sheet.title = "Hoja1"
    for column, header in enumerate(("Empresa", "Razón Social", "Fecha", "Valor", "Número de factura"), 2):
        sheet.cell(2, column, header)
    for row, num in ((3, "TEST-1"), (4, None)):
        for col, value in enumerate(("Salud", "Synthetic SAS", date(2026, 10, 31), 100, num), 2):
            sheet.cell(row, col, value)
    book.save(path)
    book.close()
    original = path.read_bytes()
    store = InvoiceWorkbook(path, tmp_path / "backups")
    assert store.registration_status(number, "Synthetic SAS", issued, amount, "COP") == expected
    assert path.read_bytes() == original
    assert not (tmp_path / "backups").exists()
