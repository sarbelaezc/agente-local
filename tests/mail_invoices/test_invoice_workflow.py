import json
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from mail_invoices import classification, main, workflow
from mail_invoices.documents import DocumentError, InvoiceCandidate
from shared.local_model import LocalModelError
from mail_invoices.ocr import TesseractOcr
from mail_invoices.settings import MailSettings


@pytest.fixture
def settings(tmp_path):
    return MailSettings(
        "11111111-2222-3333-4444-555555555555", tmp_path / "book.xlsx", tmp_path / "backups", "Hoja1", 1,
    )


@pytest.mark.parametrize(
    ("flag", "handler"),
    [
        ("--login", "login"),
        ("--scan-inbox", "scan_inbox"),
        ("--analyze-file", "analyze_file"),
        ("--classify-invoices", "classify_invoices"),
    ],
)
def test_cli_routes_to_workflow_with_unchanged_arguments(monkeypatch, settings, flag, handler):
    arguments = ["mail-invoices", flag]
    if flag == "--analyze-file":
        arguments.append("invoice.xml")
    arguments.extend(["--days", "7", "--no-model"])
    if flag == "--classify-invoices":
        arguments.extend(["--candidate-text", "SYNTH-001"])
    monkeypatch.setattr("sys.argv", arguments)
    monkeypatch.setattr(main, "load_settings", lambda path: settings)
    calls = []

    def run(*args):
        calls.append(args)
        return 1

    monkeypatch.setattr(workflow, handler, run)
    assert main.main() == 1
    if flag == "--login":
        assert calls == [(settings,)]
    elif flag == "--scan-inbox":
        assert calls == [(settings, 7)]
    elif flag == "--analyze-file":
        assert calls == [(settings, Path("invoice.xml"), False)]
    elif flag == "--classify-invoices":
        assert calls == [(settings, 7, [], False, "SYNTH-001")]
    else:
        assert calls == [(settings, 7, False)]


def test_failed_extraction_keeps_readonly_json_shape(monkeypatch, tmp_path):
    path = tmp_path / "broken.pdf"
    path.write_bytes(b"synthetic")

    def invalid_document(*args):
        raise DocumentError("Encrypted PDF")

    monkeypatch.setattr(workflow, "parse_document", invalid_document)
    results = workflow._summarize_file(path, TesseractOcr(tmp_path / "tesseract.exe"), None)
    assert results == [{
        "source": "broken.pdf", "error": "Encrypted PDF", "requires_review": True,
    }]


def test_classification_cleans_run_attachments(tmp_path, monkeypatch):
    attachments = tmp_path / "attachments"
    settings = MailSettings(
        "11111111-2222-3333-4444-555555555555", tmp_path / "book.xlsx", tmp_path, "Hoja1", 1, attachments_dir=attachments,
    )
    created = []

    def simulate(run_settings, *args, **kwargs):
        path = run_settings.attachments_dir / "classification-1" / "invoice.zip"
        path.parent.mkdir()
        path.write_bytes(b"synthetic")
        created.append(path)
        return {"messages": []}

    monkeypatch.setattr(classification, "_simulate_classification", simulate)

    assert classification.simulate_classification(settings, 30, [], False) == {"messages": []}
    assert not created[0].exists()
    assert list(attachments.iterdir()) == []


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

    def parse(data, source, ocr, member_errors):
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



@pytest.mark.parametrize("arguments,error", [
    (["--scan-inbox", "--days", "0"], "--days debe estar entre 1 y 365"),
    (["--scan-inbox", "--history-folder", "Salud"], "--history-folder requiere --classify-invoices"),
    (["--scan-inbox", "--candidate-text", "FE-1"], "--candidate-text requiere --classify-invoices"),
    (["--scan-inbox", "--lan"], "--lan solo aplica a --process-invoice-batch y --resume-invoice-batch"),
    (["--scan-inbox", "--apply"], "--apply y --older-than-days requieren --cleanup-batches"),
    (["--cleanup-batches", "--older-than-days", "-1"], "--older-than-days debe estar entre 0 y 3650"),
    (["--scan-inbox", "--batch-size", "21"], "--batch-size debe estar entre 1 y 20"),
])
def test_cli_refuses_options_that_do_not_apply(monkeypatch, capsys, arguments, error):
    monkeypatch.setattr("sys.argv", ["mail-invoices", *arguments])
    with pytest.raises(SystemExit):
        main.main()
    assert error in capsys.readouterr().err


def test_an_interrupted_command_reports_it_and_returns_130(monkeypatch, settings, capsys):
    monkeypatch.setattr("sys.argv", ["mail-invoices", "--scan-inbox"])
    monkeypatch.setattr(main, "load_settings", lambda path: settings)

    def interrupted(*args):
        raise KeyboardInterrupt
    monkeypatch.setattr(workflow, "scan_inbox", interrupted)
    assert main.main() == 130
    assert "Detenido por el usuario." in capsys.readouterr().err


def test_classification_review_prints_the_report_without_message_context(monkeypatch, settings, capsys):
    report = {"folders": [], "messages": [{"errors": [], "classification_context": {"body": "privado"}}]}
    monkeypatch.setattr(classification, "simulate_classification", lambda *a, **kw: report)
    reviewed = []
    monkeypatch.setattr(workflow, "review_classification", lambda report, store, approver: reviewed.append(approver))
    assert workflow.classify_invoices(settings, 30, [], False) == 0
    assert reviewed == [settings.approver] and "privado" not in capsys.readouterr().out
    report["messages"][0]["errors"] = ["Sin adjuntos"]
    assert workflow.classify_invoices(settings, 30, [], False) == 1


def test_the_classification_review_reports_a_store_that_cannot_save(monkeypatch):
    import sqlite3

    from mail_invoices import batch_review, review_server

    actions = {}

    class Panel:
        def __init__(self, view, routes):
            actions.update(routes)

        def run(self):
            return False

        def stop(self):
            pass

    monkeypatch.setattr(review_server, "ReviewPanel", Panel)

    def locked(report, store, raw):
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(batch_review, "save_classification", locked)
    workflow.review_classification({"folders": [], "messages": []}, object(), "Santi")
    with pytest.raises(ValueError, match="No se guardaron las decisiones"):
        actions["/api/save-decisions"]({})


def test_analyze_file_refuses_a_missing_file_and_summarizes_model_results(monkeypatch, settings, tmp_path, capsys):
    with pytest.raises(SystemExit, match="archivo existente"):
        workflow.analyze_file(settings, tmp_path / "no-existe.pdf", False)
    path = tmp_path / "factura.xml"
    path.write_bytes(b"<xml/>")
    candidate = InvoiceCandidate("factura.xml", "d", "FE-1", method="pdf_text", evidence="Factura FE-1")
    monkeypatch.setattr(workflow, "parse_document", lambda data, name, ocr, errors: [candidate])

    class Model:
        def __init__(self, url, model):
            pass

        def complete_json(self, system, user):
            raise LocalModelError("Ollama no responde")
    monkeypatch.setattr(workflow, "OllamaJsonModel", Model)
    assert workflow.analyze_file(settings, path, True) == 0
    [summary] = json.loads(capsys.readouterr().out)
    assert summary["model_error"] == "Ollama no responde" and summary["rejected_model_fields"] == []


def test_the_model_completes_a_file_and_its_summary_has_no_model_error(monkeypatch, tmp_path):
    path = tmp_path / "factura.pdf"
    path.write_bytes(b"%PDF")
    candidate = InvoiceCandidate("factura.pdf", "d", "", method="pdf_text", evidence="Factura FE-77 de prueba")
    monkeypatch.setattr(workflow, "parse_document", lambda data, name, ocr, errors: [candidate])

    class Model:
        def complete_json(self, system, user):
            return {"number": "FE-77"}
    [summary] = workflow._summarize_file(path, TesseractOcr(tmp_path / "t.exe"), Model())
    assert summary["number"] == "FE-77" and "model_error" not in summary


def test_without_the_model_a_file_is_summarized_as_read(monkeypatch, tmp_path):
    path = tmp_path / "factura.xml"
    path.write_bytes(b"<xml/>")
    candidate = InvoiceCandidate("factura.xml", "d", "FE-1", method="xml")
    monkeypatch.setattr(workflow, "parse_document", lambda data, name, ocr, errors: [candidate])
    [summary] = workflow._summarize_file(path, TesseractOcr(tmp_path / "t.exe"), None)
    assert summary["number"] == "FE-1" and summary["rejected_model_fields"] == []
