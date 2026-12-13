from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest

from mail_invoices import classification, main, workflow
from mail_invoices.documents import DocumentError, InvoiceCandidate
from shared.local_model import LocalModelError
from mail_invoices.ocr import TesseractOcr
from mail_invoices.settings import MailSettings


@pytest.fixture
def settings(tmp_path):
    return MailSettings(
        "11111111-2222-3333-4444-555555555555", tmp_path / "book.xlsx", tmp_path / "backups", "Hoja1",
    )


def test_cli_routes_login_to_the_workflow(monkeypatch, settings):
    monkeypatch.setattr("sys.argv", ["mail-invoices", "--login"])
    monkeypatch.setattr(main, "load_settings", lambda path: settings)
    calls = []

    def run(*args):
        calls.append(args)
        return 1

    monkeypatch.setattr(workflow, "login", run)
    assert main.main() == 1
    assert calls == [(settings,)]


@pytest.mark.parametrize("flag", [
    "--scan-inbox", "--analyze-file", "--classify-invoices", "--history-folder", "--candidate-text", "--no-model",
])
def test_the_removed_read_only_modes_are_refused(monkeypatch, capsys, flag):
    monkeypatch.setattr("sys.argv", ["mail-invoices", "--login", flag, "x"])
    with pytest.raises(SystemExit):
        main.main()
    assert "unrecognized arguments" in capsys.readouterr().err


def test_a_damaged_file_is_reported_for_review(monkeypatch, tmp_path):
    path = tmp_path / "broken.pdf"
    path.write_bytes(b"synthetic")

    def invalid_document(*args):
        raise DocumentError("Encrypted PDF")

    monkeypatch.setattr(workflow, "parse_document", invalid_document)
    extracted, issues = workflow._extract_file(path, TesseractOcr(tmp_path / "tesseract.exe"), None)
    assert extracted == [] and issues == [{
        "source": "broken.pdf", "error": "Encrypted PDF", "requires_review": True,
    }]


def test_classification_report_uses_relative_archive_source(tmp_path):
    candidate = InvoiceCandidate(
        source="invoice.zip:invoice.xml", digest="synthetic", number="TEST-1",
        legal_name="Synthetic SAS", issued=date(2026, 10, 31),
        amount=Decimal("100"), currency="COP", method="xml",
    )

    result = classification._with_archive_path(
        candidate, tmp_path / "classification-1" / "invoice.zip",
    )

    assert result.source == "classification-1/invoice.zip:invoice.xml"


def test_extract_file_keeps_valid_zip_invoices_and_reports_failed_member(monkeypatch, tmp_path):
    path = tmp_path / "invoice.zip"
    path.write_bytes(b"synthetic")
    candidate = InvoiceCandidate(source="invoice.zip:a.xml", digest="test", method="pdf_text")

    def parse(data, source, ocr, member_errors, reading):
        member_errors.append(("invoice.zip:other.pdf", "PDF escaneado"))
        return [candidate]

    def unavailable_model(*args):
        raise LocalModelError("Model unavailable")

    monkeypatch.setattr(workflow, "parse_document", parse)
    monkeypatch.setattr(workflow, "complete_candidate", unavailable_model)
    extracted, issues = workflow._extract_file(path, None, object())
    assert extracted == [(candidate, (), "Model unavailable")]
    assert issues == [
        {"source": "invoice.zip:other.pdf", "error": "PDF escaneado", "requires_review": True},
    ]


def test_only_the_candidates_within_the_room_of_the_message_go_to_the_model(monkeypatch, tmp_path):
    path = tmp_path / "muchas.zip"
    path.write_bytes(b"synthetic")
    candidates = [InvoiceCandidate(source=f"muchas.zip:{n}.pdf", digest="d", method="pdf_text") for n in range(5)]
    asked = []
    monkeypatch.setattr(workflow, "parse_document", lambda *args: candidates)
    monkeypatch.setattr(workflow, "complete_candidate", lambda candidate, model: asked.append(candidate) or SimpleNamespace(candidate=candidate, rejected=()))
    extracted, _ = workflow._extract_file(path, None, object(), room=2)
    assert len(extracted) == 5 and asked == candidates[:2]


def test_a_message_with_too_many_invoices_stops_reading_and_cannot_be_approved(monkeypatch, tmp_path):
    rooms = []

    def extract(path, ocr, model, reading, room=None):
        rooms.append((path.name, room))
        return [(InvoiceCandidate(source=f"{path.name}:{n}", digest="d", method="pdf_text"), (), None) for n in range(15)], []

    monkeypatch.setattr(workflow, "_extract_file", extract)
    paths = []
    for name in ("a.zip", "b.zip", "c.zip"):
        paths.append(tmp_path / name)
        paths[-1].write_bytes(b"synthetic")
    errors = []
    classification.review_items(paths, "Facturas", None, object(), errors, [])
    assert rooms == [("a.zip", 20), ("b.zip", 5)]  # c.zip is never read
    assert errors == [classification.TOO_MANY_CANDIDATES]


@pytest.mark.parametrize("arguments,error", [
    (["--login", "--days", "0"], "--days debe estar entre 1 y 365"),
    (["--login", "--lan"], "--lan solo aplica a --process-invoice-batch y --resume-invoice-batch"),
    (["--login", "--apply"], "--apply y --older-than-days requieren --cleanup-batches"),
    (["--cleanup-batches", "--older-than-days", "-1"], "--older-than-days debe estar entre 0 y 3650"),
    (["--login", "--batch-size", "21"], "--batch-size debe estar entre 1 y 20"),
])
def test_cli_refuses_options_that_do_not_apply(monkeypatch, capsys, arguments, error):
    monkeypatch.setattr("sys.argv", ["mail-invoices", *arguments])
    with pytest.raises(SystemExit):
        main.main()
    assert error in capsys.readouterr().err


def test_an_interrupted_command_reports_it_and_returns_130(monkeypatch, settings, capsys):
    monkeypatch.setattr("sys.argv", ["mail-invoices", "--login"])
    monkeypatch.setattr(main, "load_settings", lambda path: settings)

    def interrupted(*args):
        raise KeyboardInterrupt
    monkeypatch.setattr(workflow, "login", interrupted)
    assert main.main() == 130
    assert "Detenido por el usuario." in capsys.readouterr().err


def test_the_model_completes_a_file_without_a_model_error(monkeypatch, tmp_path):
    path = tmp_path / "factura.pdf"
    path.write_bytes(b"%PDF")
    candidate = InvoiceCandidate("factura.pdf", "d", "", method="pdf_text", evidence="Factura FE-77 de prueba")
    monkeypatch.setattr(workflow, "parse_document", lambda data, name, ocr, errors, reading: [candidate])

    class Model:
        def complete_json(self, system, user):
            return {"number": "FE-77"}
    [(completed, rejected, error)] = workflow._extract_file(path, TesseractOcr(tmp_path / "t.exe"), Model())[0]
    assert completed.number == "FE-77" and rejected == () and error is None


def test_without_the_model_a_file_is_kept_as_read(monkeypatch, tmp_path):
    path = tmp_path / "factura.xml"
    path.write_bytes(b"<xml/>")
    candidate = InvoiceCandidate("factura.xml", "d", "FE-1", method="xml")
    monkeypatch.setattr(workflow, "parse_document", lambda data, name, ocr, errors, reading: [candidate])
    assert workflow._extract_file(path, TesseractOcr(tmp_path / "t.exe"), None) == ([(candidate, (), None)], [])
