from __future__ import annotations

import pytest

from mail_invoices import main, workflow
from mail_invoices.mailbox import MailboxError
from mail_invoices.settings import MailSettings
from shared.storage import data_root


@pytest.fixture
def settings(tmp_path, monkeypatch):
    value = MailSettings("11111111-2222-3333-4444-555555555555", tmp_path / "book.xlsx", tmp_path, "Hoja1")
    monkeypatch.setattr(main, "load_settings", lambda path: value)
    return value


def logs():
    return sorted((data_root() / "MailInvoiceAgent" / "logs").glob("*.log"))


def test_a_batch_run_leaves_its_log_with_progress_and_result(settings, monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["mail-invoices", "--resume-invoice-batch"])
    assert main.main() == 0
    [path] = logs()
    assert path.name.endswith("-resume.log")
    text = path.read_text(encoding="utf-8")
    assert "facturas: resume" in text
    assert "Sin correos pendientes para retomar" in text  # progress on standard error
    assert "No hay correos pendientes" in text  # the batch report is kept
    assert "Resultado: sin errores." in text and "fin: terminado" in text
    assert "Sin correos pendientes para retomar" in capsys.readouterr().err


def test_a_stop_leaves_its_reason_and_place_in_the_log(settings, monkeypatch):
    monkeypatch.setattr("sys.argv", ["mail-invoices", "--login"])

    def expired(*args):
        raise MailboxError("La sesion de Microsoft vencio; ejecuta --login")

    monkeypatch.setattr(workflow, "login", expired)
    assert main.main() == 1
    text = logs()[0].read_text(encoding="utf-8")
    assert "Detenido: La sesion de Microsoft vencio" in text
    assert "Punto de parada: main.py" in text


def test_a_log_path_outside_the_invoice_logs_folder_is_refused(settings, monkeypatch, tmp_path):
    ran = []
    monkeypatch.setattr(workflow, "login", lambda *args: ran.append(True) or 0)
    monkeypatch.setattr("sys.argv", [
        "mail-invoices", "--login", "--log-file", str(tmp_path / "20261118-100000-batch.log"),
    ])
    assert main.main() == 1
    assert ran == [] and logs() == []


def test_capture_reads_the_mailbox_and_prints_counts_only(settings, monkeypatch, capsys):
    from contextlib import contextmanager

    from mail_invoices import case_capture, mailbox

    opened = []

    @contextmanager
    def fake_mailbox(value):
        opened.append(value)
        yield "buzon"

    def fake_capture(config, box, data_dir, today, ocr):
        assert (config, box, ocr) == (settings, "buzon", "ocr")
        return case_capture.CaptureSummary(folders=2, messages=3, folder_cases=2, field_cases=1, unmatched=1)

    monkeypatch.setattr(mailbox, "open_mailbox", fake_mailbox)
    monkeypatch.setattr(case_capture, "capture_cases", fake_capture)
    monkeypatch.setattr(workflow, "_build_ocr", lambda value: "ocr")
    monkeypatch.setattr("sys.argv", ["mail-invoices", "--capture-cases"])
    assert main.main() == 0 and opened == [settings]
    output = capsys.readouterr().out
    assert "2 de carpeta y 1 de campos (0 ya existían). Leídos 3 correos de 2 carpetas" in output
    assert logs()[0].name.endswith("-capture-cases.log")


def test_evaluate_model_scores_the_synthetic_cases_and_saves_the_result(settings, monkeypatch, capsys):
    import shared.local_model

    class Fake:
        def __init__(self, url, model):
            pass

        def complete_json(self, system, user):
            return {"folder": None, "reason": "x"} if "<documento>" not in user else {}

    monkeypatch.setattr(shared.local_model, "OllamaJsonModel", Fake)
    monkeypatch.setattr("sys.argv", ["mail-invoices", "--evaluate-model", "--cases", "synthetic"])
    assert main.main() == 0
    output = capsys.readouterr().out
    assert "Evaluación de facturas (sinteticos)" in output and "Campos de factura: 6 casos, 0 aprobados" in output
    assert list((data_root() / "MailInvoiceAgent" / "eval" / "resultados").glob("*-sinteticos.json"))
    assert logs()[0].name.endswith("-evaluate-model.log")


def test_evaluate_model_without_cases_stops(settings, monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["mail-invoices", "--evaluate-model", "--cases", "real"])
    assert main.main() == 1
    assert "invoices-capture-cases" in capsys.readouterr().err


def test_cases_requires_evaluate_model(settings, monkeypatch):
    monkeypatch.setattr("sys.argv", ["mail-invoices", "--login", "--cases", "real"])
    with pytest.raises(SystemExit) as stop:
        main.main()
    assert stop.value.code == 2


def test_only_the_last_ten_invoice_logs_are_kept(settings, monkeypatch):
    folder = data_root() / "MailInvoiceAgent" / "logs"
    folder.mkdir(parents=True)
    for day in range(1, 13):
        (folder / f"202611{day:02d}-100000-batch.log").write_text("anterior", encoding="utf-8")
    monkeypatch.setattr("sys.argv", ["mail-invoices", "--resume-invoice-batch"])
    main.main()
    names = [path.name for path in logs()]
    assert len(names) == 10 and "20261101-100000-batch.log" not in names
