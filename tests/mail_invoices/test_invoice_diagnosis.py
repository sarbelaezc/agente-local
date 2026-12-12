from pathlib import Path

import pytest
import yaml

from mail_invoices import gmail_mailbox, graph_mailbox, main
from mail_invoices import diagnosis as invoice_diagnosis
from mail_invoices.diagnosis import first_missing
from mail_invoices.settings import GRAPH_CLIENT_ID_MESSAGE, GraphClientIdError, load_settings

CLIENT_ID = "11111111-2222-3333-4444-555555555555"
PLACEHOLDER = "00000000-0000-0000-0000-000000000000"
ANSWERS_OK = lambda url, model: True  # noqa: E731


def _config(tmp_path: Path, client_id: str | None = CLIENT_ID, **overrides) -> Path:
    invoices = {"workbook": str(tmp_path / "book.xlsx"), "backup_dir": str(tmp_path / "backups")}
    invoices.update(overrides)
    data = {"ollama": {"url": "http://127.0.0.1:11434", "model": "invoice-model"}, "invoices": invoices}
    if client_id is not None:
        data["microsoft"] = {"client_id": client_id}
    path = tmp_path / "configuracion.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


def _complete(tmp_path: Path, **overrides) -> Path:
    """A configuration with every file it names in place (Graph unless overridden)."""
    (tmp_path / "book.xlsx").write_bytes(b"x")
    graph_mailbox.token_cache_path().parent.mkdir(parents=True, exist_ok=True)
    graph_mailbox.token_cache_path().write_bytes(b"x")
    return _config(tmp_path, **overrides)


def test_missing_configuration_file(tmp_path):
    missing = first_missing(tmp_path / "configuracion.yaml", ollama=ANSWERS_OK)

    assert missing.anchor == "8-facturas-invoices"
    assert "configuracion.yaml" in missing.what and "configuracion.example.yaml" in missing.next_step


def test_invalid_settings_file_shows_its_error(tmp_path):
    path = tmp_path / "configuracion.yaml"
    path.write_text("invoices: [1, 2]\n", encoding="utf-8")

    missing = first_missing(path, ollama=ANSWERS_OK)

    assert missing.anchor == "8-facturas-invoices"
    assert "invoices debe ser una sección con claves" in missing.message


def test_settings_with_a_value_of_the_wrong_type_are_reported_not_raised(tmp_path, monkeypatch):
    path = _config(tmp_path)

    def wrong_type(config):
        raise TypeError("valor de tipo incorrecto")

    monkeypatch.setattr(invoice_diagnosis, "load_settings", wrong_type)

    missing = first_missing(path, ollama=ANSWERS_OK)

    assert missing.anchor == "8-facturas-invoices"
    assert "TypeError" in missing.message


@pytest.mark.parametrize("client_id", [None, PLACEHOLDER])
def test_graph_client_id_missing_or_placeholder(tmp_path, client_id):
    path = _config(tmp_path, client_id=client_id)

    missing = first_missing(path, ollama=ANSWERS_OK)

    assert missing.anchor == "4-app-de-microsoft-outlook"
    assert "microsoft.client_id" in missing.what


def test_gmail_client_file_missing(tmp_path):
    path = _config(
        tmp_path, provider="gmail", client_id=None, gmail_client_secrets=str(tmp_path / "client.json"),
    )

    missing = first_missing(path, ollama=ANSWERS_OK)

    assert missing.anchor == "5-cliente-de-google-gmail"


def test_graph_session_missing(tmp_path):
    path = _config(tmp_path)

    missing = first_missing(path, ollama=ANSWERS_OK)

    assert missing.anchor == "8-facturas-invoices"
    assert "login -Mailbox facturas" in missing.next_step


def test_gmail_session_missing(tmp_path):
    secrets = tmp_path / "client.json"
    secrets.write_text("{}", encoding="utf-8")
    path = _config(tmp_path, provider="gmail", client_id=None, gmail_client_secrets=str(secrets))

    missing = first_missing(path, ollama=ANSWERS_OK)

    assert "login -Mailbox facturas" in missing.next_step
    assert not gmail_mailbox.gmail_token_path().exists()


def test_workbook_missing(tmp_path):
    path = _complete(tmp_path)
    (tmp_path / "book.xlsx").unlink()

    missing = first_missing(path, ollama=ANSWERS_OK)

    assert missing.anchor == "8-facturas-invoices"
    assert "libro de Excel" in missing.what


def test_ollama_not_running(tmp_path):
    missing = first_missing(_complete(tmp_path), ollama=lambda url, model: None)

    assert missing.anchor == "2-ollama"
    assert missing.what == "Ollama activo"


def test_ollama_model_not_installed(tmp_path):
    missing = first_missing(_complete(tmp_path), ollama=lambda url, model: False)

    assert missing.anchor == "2-ollama"
    assert "invoice-model" in missing.what


def test_ocr_configured_without_tesseract(tmp_path):
    path = _complete(tmp_path, ocr={"tesseract_executable": str(tmp_path / "tesseract.exe")})

    missing = first_missing(path, ollama=ANSWERS_OK)

    assert missing.anchor == "9-ocr-para-pdf-escaneados-opcional"


def test_no_ocr_section_does_not_require_tesseract(tmp_path):
    assert first_missing(_complete(tmp_path), ollama=ANSWERS_OK) is None


def test_complete_invoice_configuration_has_nothing_missing(tmp_path):
    tesseract = tmp_path / "tesseract.exe"
    tesseract.write_bytes(b"x")
    path = _complete(tmp_path, ocr={"tesseract_executable": str(tesseract)})

    assert first_missing(path, ollama=ANSWERS_OK) is None


def test_complete_gmail_configuration_has_nothing_missing(tmp_path):
    secrets = tmp_path / "client.json"
    secrets.write_text("{}", encoding="utf-8")
    gmail_mailbox.gmail_token_path().parent.mkdir(parents=True, exist_ok=True)
    gmail_mailbox.gmail_token_path().write_text("{}", encoding="utf-8")
    (tmp_path / "book.xlsx").write_bytes(b"x")
    path = _config(tmp_path, provider="gmail", client_id=None, gmail_client_secrets=str(secrets))

    assert first_missing(path, ollama=ANSWERS_OK) is None


def test_invoice_diagnosis_never_contacts_a_mailbox_or_writes(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("the diagnosis must not create a mailbox client")

    for name in dir(graph_mailbox):
        if name.endswith("Mailbox") or name.endswith("Client"):
            monkeypatch.setattr(graph_mailbox, name, forbidden, raising=False)
    for name in dir(gmail_mailbox):
        if name.endswith("Mailbox") or name.endswith("Client"):
            monkeypatch.setattr(gmail_mailbox, name, forbidden, raising=False)
    path = _complete(tmp_path)
    before = sorted(str(item.relative_to(tmp_path)) for item in tmp_path.rglob("*"))
    data_before = sorted(str(item) for item in graph_mailbox.token_cache_path().parent.rglob("*"))

    first_missing(path, ollama=ANSWERS_OK)
    first_missing(tmp_path / "absent.yaml", ollama=ANSWERS_OK)

    assert sorted(str(item.relative_to(tmp_path)) for item in tmp_path.rglob("*")) == before
    assert sorted(str(item) for item in graph_mailbox.token_cache_path().parent.rglob("*")) == data_before


def test_the_client_id_step_is_told_by_error_type_not_by_message(tmp_path, monkeypatch):
    with pytest.raises(GraphClientIdError, match="microsoft.client_id"):
        load_settings(_config(tmp_path, client_id=PLACEHOLDER))
    path = _config(tmp_path)

    def raises(error):
        def load(_path):
            raise error
        return load

    monkeypatch.setattr(invoice_diagnosis, "load_settings", raises(GraphClientIdError(GRAPH_CLIENT_ID_MESSAGE)))
    missing = first_missing(path, ollama=ANSWERS_OK)
    assert missing.anchor == "4-app-de-microsoft-outlook" and "microsoft.client_id" in missing.what
    # The same text in a plain ValueError is just an invalid configuration.
    monkeypatch.setattr(invoice_diagnosis, "load_settings", raises(ValueError(GRAPH_CLIENT_ID_MESSAGE)))
    missing = first_missing(path, ollama=ANSWERS_OK)
    assert missing.anchor == "8-facturas-invoices" and "una configuración válida" in missing.what


def _check_config(monkeypatch, config: Path) -> int:
    monkeypatch.setattr(invoice_diagnosis.first_missing, "__defaults__", (ANSWERS_OK,))
    monkeypatch.setattr(main, "config_path", lambda: config)
    monkeypatch.setattr("sys.argv", ["mail-invoices", "--check-config"])
    return main.main()


def test_check_config_command_reports_what_is_missing_and_exits_with_one(tmp_path, monkeypatch, capsys):
    assert _check_config(monkeypatch, tmp_path / "configuracion.yaml") == 1
    captured = capsys.readouterr()
    assert "configuracion.yaml" in captured.err and "Siguiente paso" in captured.err
    assert "completa" not in captured.out


def test_check_config_warns_first_when_the_data_folder_is_synced(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(main, "synced_folder_warning", lambda folder: "Aviso: la carpeta de datos está en OneDrive.")
    assert _check_config(monkeypatch, _complete(tmp_path)) == 0
    assert capsys.readouterr().err.startswith("Aviso: la carpeta de datos está en OneDrive.")


def test_check_config_warns_when_other_accounts_reach_the_data(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(main, "shared_folder_warning", lambda folder: "Aviso: otras cuentas pueden acceder.")
    assert _check_config(monkeypatch, _complete(tmp_path)) == 0
    assert "Aviso: otras cuentas pueden acceder." in capsys.readouterr().err


def test_check_config_command_confirms_a_complete_configuration(tmp_path, monkeypatch, capsys):
    assert _check_config(monkeypatch, _complete(tmp_path)) == 0
    assert "La configuración de facturas está completa." in capsys.readouterr().out
