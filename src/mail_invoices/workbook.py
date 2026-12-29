from __future__ import annotations

import hashlib
import os
import re
import shutil
import tempfile
from copy import copy
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from zipfile import BadZipFile

from openpyxl import load_workbook
from openpyxl.utils import get_column_letter, range_boundaries
from openpyxl.utils.exceptions import InvalidFileException
from openpyxl.workbook.workbook import Workbook
from openpyxl.worksheet.worksheet import Worksheet


BACKUPS_TO_KEEP = 5


class WorkbookError(ValueError):
    pass


@dataclass(frozen=True)
class ReviewedInvoice:
    company: str
    legal_name: str
    issued: date
    amount: Decimal
    number: str
    currency: str
    legacy_row: int | None = None
    confirmed_new: bool = False

    def validate(self) -> None:
        for value in (self.company, self.legal_name, self.number):
            if not value.strip() or len(value) > 500 or any(ord(c) < 32 for c in value):
                raise WorkbookError("La empresa, la razón social y el número de factura deben ser texto válido")
        if self.currency != "COP":
            raise WorkbookError("Solo se pueden guardar valores confirmados en COP en la columna Valor")
        if not self.amount.is_finite() or self.amount <= 0:
            raise WorkbookError("El valor de la factura debe ser positivo y finito")
        if self.amount != self.amount.quantize(Decimal("0.01")):
            raise WorkbookError("El valor de la factura tiene más de dos decimales")
        if not isinstance(self.issued, date):
            raise WorkbookError("Falta la fecha de emisión de la factura")


@dataclass(frozen=True)
class RegisteredRow:
    """An invoice already in the workbook, as the person approved it."""

    legal_name: str
    issued: date
    amount: Decimal
    number: str


@dataclass(frozen=True)
class RecordResult:
    number: str
    row: int
    inserted: bool


def _open(path: Path) -> Workbook:
    """The workbook at path; a damaged file is a workbook error, not a crash."""
    try:
        return load_workbook(path)
    except (BadZipFile, InvalidFileException) as exc:
        raise WorkbookError("El libro de facturas está dañado o no es un archivo XLSX") from exc


def _normalized(text: object) -> str:
    return " ".join(str(text or "").split()).casefold()


def _cell_date(value: object) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    return value if isinstance(value, date) else None


def _matches_row(sheet: Worksheet, row: int, invoice: ReviewedInvoice) -> bool:
    if (
        _normalized(sheet.cell(row, 3).value) != _normalized(invoice.legal_name)
        or _cell_date(sheet.cell(row, 4).value) != invoice.issued
    ):
        return False
    amount = sheet.cell(row, 5).value
    if amount is None:
        return False
    if isinstance(amount, bool) or not isinstance(amount, (int, float, Decimal)):
        # Same supplier and date with an unreadable amount: a person must decide, not the agent.
        raise WorkbookError(f"La fila {row} del libro tiene un valor no numérico; corrígelo antes de continuar")
    return Decimal(str(amount)) == invoice.amount


def _previous_amount_format(sheet: Worksheet, row: int) -> str:
    for previous in range(row - 1, 2, -1):
        cell = sheet.cell(previous, 5)
        if cell.value is not None and cell.data_type == "n":
            return cell.number_format
    return "#,##0.00"


def _rows_with_number(sheet: Worksheet, legal_name: str, number: str) -> list[int]:
    """Rows already holding this supplier's invoice number."""
    return [
        row for row in range(3, sheet.max_row + 1)
        if _normalized(sheet.cell(row, 3).value) == _normalized(legal_name)
        and _normalized(sheet.cell(row, 6).value) == _normalized(number)
    ]


def _place(sheet: Worksheet, invoice: ReviewedInvoice) -> tuple[RecordResult, str | None]:
    """Put one reviewed invoice in the sheet: its existing row, a confirmed historical row or a new one.

    Returns the result and the amount format the saved row must have (None when it is not checked).
    """
    exact = _rows_with_number(sheet, invoice.legal_name, invoice.number)
    if len(exact) > 1:
        raise WorkbookError("El número de factura está repetido en el libro")
    if exact:
        row = exact[0]
        if not _matches_row(sheet, row, invoice):
            raise WorkbookError("El número de factura coincide, pero su fecha o valor no")
        if _normalized(sheet.cell(row, 2).value) != _normalized(invoice.company):
            raise WorkbookError("El número de factura coincide, pero su empresa aprobada no")
        return RecordResult(invoice.number, row, False), None
    legacy = [
        row for row in range(3, sheet.max_row + 1)
        if sheet.cell(row, 6).value is None and _matches_row(sheet, row, invoice)
    ]
    if invoice.legacy_row is not None:
        if invoice.legacy_row not in legacy:
            raise WorkbookError("La fila histórica confirmada ya no coincide con la factura")
        row = invoice.legacy_row
        if _normalized(sheet.cell(row, 2).value) != _normalized(invoice.company):
            raise WorkbookError("La fila histórica coincide, pero su empresa aprobada no")
        sheet.cell(row, 6, invoice.number).data_type = "s"
        return RecordResult(invoice.number, row, False), None
    if legacy and not invoice.confirmed_new:
        raise WorkbookError(
            f"Posible duplicado histórico en las filas {legacy}; revísalo antes de registrar"
        )
    row = max(sheet.max_row + 1, 3)
    values = (
        invoice.company, invoice.legal_name, invoice.issued,
        float(invoice.amount), invoice.number,
    )
    for column, value in enumerate(values, start=2):
        cell = sheet.cell(row, column, value)
        if row > 3:
            cell._style = copy(sheet.cell(row - 1, column)._style)
        if isinstance(value, str):
            cell.data_type = "s"
    sheet.cell(row, 4).number_format = "yyyy-mm-dd"
    amount_format = _previous_amount_format(sheet, row)
    sheet.cell(row, 5).number_format = amount_format
    return RecordResult(invoice.number, row, True), amount_format


def _extend_filter(sheet: Worksheet) -> None:
    """Make the filter over the headers cover every invoice row, number column included.

    Excel sorts only the filter's range: a column left out stays in place and its numbers
    end up beside other invoices. The remembered sort had the old range, so it is dropped.
    """
    if not sheet.auto_filter.ref:
        return
    left, top, right, bottom = range_boundaries(sheet.auto_filter.ref)
    wanted = f"{get_column_letter(left)}{top}:{get_column_letter(max(right, 6))}{max(bottom, sheet.max_row)}"
    if top == 2 and wanted != sheet.auto_filter.ref:
        sheet.auto_filter.ref = wanted
        sheet.auto_filter.sortState = None


class InvoiceWorkbook:
    def __init__(self, path: Path, backup_dir: Path, sheet_name: str = "Hoja1") -> None:
        self.path = path
        self.backup_dir = backup_dir
        self.sheet_name = sheet_name

    def _sheet(self, workbook: Workbook) -> Worksheet:
        if self.sheet_name not in workbook.sheetnames:
            raise WorkbookError("No existe la hoja de facturas configurada")
        sheet = workbook[self.sheet_name]
        if not isinstance(sheet, Worksheet):
            raise WorkbookError("La hoja de facturas configurada no es una hoja de cálculo")
        headers = [sheet.cell(2, column).value for column in range(2, 6)]
        if headers != ["Empresa", "Raz\u00f3n Social", "Fecha", "Valor"]:
            raise WorkbookError("Los encabezados del libro no coinciden con el esquema revisado B2:E2")
        number_header = sheet.cell(2, 6).value
        if number_header not in (None, "N\u00famero de factura"):
            raise WorkbookError("La columna F está ocupada; no se sobrescribe")
        if number_header is None and any(
            sheet.cell(row, 6).value is not None for row in range(3, sheet.max_row + 1)
        ):
            raise WorkbookError("La columna F tiene datos sin el encabezado esperado")
        return sheet

    def legacy_matches(self, invoice: ReviewedInvoice) -> tuple[int, ...]:
        workbook = _open(self.path)
        try:
            sheet = self._sheet(workbook)
            return tuple(
                row for row in range(3, sheet.max_row + 1)
                if sheet.cell(row, 6).value is None and _matches_row(sheet, row, invoice)
            )
        finally:
            workbook.close()

    def registered_rows(self) -> list[RegisteredRow]:
        """Every row with a supplier, a date and a numeric amount; read-only.

        Older rows have no invoice number: their number is empty.
        """
        workbook = _open(self.path)
        try:
            sheet = self._sheet(workbook)
            rows = []
            for row in range(3, sheet.max_row + 1):
                legal_name = " ".join(str(sheet.cell(row, 3).value or "").split())
                issued = _cell_date(sheet.cell(row, 4).value)
                amount = sheet.cell(row, 5).value
                if not legal_name or issued is None or isinstance(amount, bool) or not isinstance(amount, (int, float, Decimal)):
                    continue
                number = " ".join(str(sheet.cell(row, 6).value or "").split())
                rows.append(RegisteredRow(legal_name, issued, Decimal(str(amount)), number))
            return rows
        finally:
            workbook.close()

    def company_suggestions(self) -> dict[str, str]:
        """Maps normalized legal names to the company used in every historical row.

        Legal names recorded under more than one company are left out, so the
        reviewer decides instead of the agent guessing.
        """
        workbook = _open(self.path)
        try:
            sheet = self._sheet(workbook)
            seen: dict[str, set[str]] = {}
            for row in range(3, sheet.max_row + 1):
                legal_name = _normalized(sheet.cell(row, 3).value)
                company = " ".join(str(sheet.cell(row, 2).value or "").split())
                if legal_name and company:
                    seen.setdefault(legal_name, set()).add(company)
            return {name: next(iter(companies)) for name, companies in seen.items() if len(companies) == 1}
        finally:
            workbook.close()

    def registration_status(
        self, number: str, legal_name: str, issued: date | None,
        amount: Decimal | None, currency: str,
        *, company: str | None = None,
    ) -> str:
        """Read-only evidence for classification; historical matches do not authorize moves."""
        if not number.strip() or not legal_name.strip() or issued is None or amount is None:
            return "incomplete"
        if currency != "COP" or not amount.is_finite() or amount <= 0:
            return "incomplete"
        workbook = _open(self.path)
        try:
            sheet = self._sheet(workbook)
            matches = _rows_with_number(sheet, legal_name, number)
            if len(matches) > 1:
                return "conflict"
            invoice = ReviewedInvoice(legal_name, legal_name, issued, amount, number, currency)
            if matches:
                if company is not None and _normalized(sheet.cell(matches[0], 2).value) != _normalized(company):
                    return "conflict"
                return "registered" if _matches_row(sheet, matches[0], invoice) else "conflict"
            historical = any(
                sheet.cell(row, 6).value is None and _matches_row(sheet, row, invoice)
                for row in range(3, sheet.max_row + 1)
            )
            return "historical_review" if historical else "not_registered"
        finally:
            workbook.close()

    def _prune_backups(self) -> None:
        """Keep only the newest backups of this workbook; each one holds every earlier write.

        Runs after the workbook was replaced and verified. Only files named like this
        workbook's backups are touched. A copy that cannot be deleted is left in place:
        an extra backup is harmless, and the write itself already succeeded.
        """
        pattern = re.compile(rf"{re.escape(self.path.stem)}-\d{{8}}-\d{{6}}-\d{{6}}\.xlsx")
        backups = sorted(
            (path for path in self.backup_dir.iterdir() if path.is_file() and pattern.fullmatch(path.name)),
            key=lambda path: path.name,
            reverse=True,
        )
        for old in backups[BACKUPS_TO_KEEP:]:
            try:
                old.unlink()
            except OSError:
                continue

    def record(self, invoices: list[ReviewedInvoice]) -> list[RecordResult]:
        """Commit only reviewed records, with backup, conflict detection and verification."""
        if not invoices:
            raise WorkbookError("No hay facturas aprobadas para registrar")
        for invoice in invoices:
            invoice.validate()
        if self.path.suffix.lower() != ".xlsx":
            raise WorkbookError("Solo se admite el formato de libro XLSX revisado")
        if self.path.with_name("~$" + self.path.name).exists():
            # Transient, not a conflict: batch approvals stay retryable instead of blocked.
            raise PermissionError("Cierra el libro en Excel antes de aprobar un lote")
        original_hash = hashlib.sha256(self.path.read_bytes()).hexdigest()
        workbook = _open(self.path)
        temporary: Path | None = None
        try:
            sheet = self._sheet(workbook)
            original_values = {
                (name, cell.coordinate): cell.value
                for name in workbook.sheetnames
                if isinstance(workbook[name], Worksheet)
                for row in workbook[name].iter_rows()
                for cell in row if cell.value is not None
            }
            sheet.cell(2, 6, "N\u00famero de factura")
            sheet.cell(2, 6)._style = copy(sheet.cell(2, 5)._style)
            results = []
            expected_formats: dict[int, str] = {}
            for invoice in invoices:
                result, amount_format = _place(sheet, invoice)
                if amount_format is not None:
                    expected_formats[result.row] = amount_format
                results.append(result)
            _extend_filter(sheet)
            with tempfile.NamedTemporaryFile(
                suffix=".xlsx", prefix=".invoices-", dir=self.path.parent, delete=False
            ) as stream:
                temporary = Path(stream.name)
            workbook.save(temporary)
            self._verify_saved(temporary, original_values, invoices, results, expected_formats)
            self._replace_with_backup(temporary, original_hash)
            temporary = None
            self._prune_backups()
            return results
        finally:
            workbook.close()
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def _verify_saved(
        self, saved: Path, original_values: dict[tuple[str, str], object],
        invoices: list[ReviewedInvoice], results: list[RecordResult], expected_formats: dict[int, str],
    ) -> None:
        """Read the saved copy back: no existing value changed and every approved invoice is as reviewed."""
        verification = _open(saved)
        try:
            verified_sheet = self._sheet(verification)
            for (name, coordinate), value in original_values.items():
                if verification[name][coordinate].value != value:
                    raise WorkbookError("Falló la verificación al guardar: cambió un valor existente")
            for invoice, result in zip(invoices, results, strict=True):
                if (
                    not _matches_row(verified_sheet, result.row, invoice)
                    or _normalized(verified_sheet.cell(result.row, 6).value)
                    != _normalized(invoice.number)
                ):
                    raise WorkbookError("Falló la verificación al guardar una factura aprobada")
                if (
                    _normalized(verified_sheet.cell(result.row, 2).value) != _normalized(invoice.company)
                ):
                    raise WorkbookError("Falló la verificación al guardar la empresa aprobada")
            for row, number_format in expected_formats.items():
                if verified_sheet.cell(row, 5).number_format != number_format:
                    raise WorkbookError("Falló la verificación al guardar el formato del valor")
        finally:
            verification.close()

    def _replace_with_backup(self, saved: Path, original_hash: str) -> None:
        """Replace the workbook with the verified copy, only if it did not change and its backup is exact."""
        if hashlib.sha256(self.path.read_bytes()).hexdigest() != original_hash:
            raise WorkbookError("El libro cambió durante la revisión; no se sobrescribió nada")
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        backup = self.backup_dir / (
            f"{self.path.stem}-{datetime.now():%Y%m%d-%H%M%S-%f}.xlsx"
        )
        shutil.copy2(self.path, backup)
        if hashlib.sha256(backup.read_bytes()).hexdigest() != original_hash:
            raise WorkbookError("Falló la verificación de la copia; el libro no se sobrescribió")
        os.replace(saved, self.path)
