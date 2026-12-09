import pytest
import yaml

from mail_invoices.settings import MailSettings, load_settings
from shared.storage import data_root

CLIENT_ID = "11111111-2222-3333-4444-555555555555"
INVOICES = {"workbook": "book.xlsx", "backup_dir": "backups", "approver": "Test"}
OLLAMA = {"url": "http://localhost:11434", "model": "invoice-model"}


def _write(tmp_path, data, name="configuracion.yaml"):
    path = tmp_path / name
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


def _config(tmp_path, invoices=None, **sections):
    """A configuration with the shared sections and an invoices section."""
    data = {"ollama": OLLAMA, "microsoft": {"client_id": CLIENT_ID}, **sections}
    data["invoices"] = INVOICES if invoices is None else invoices
    return _write(tmp_path, data)


def test_the_invoices_use_the_shared_ollama_and_azure_app(tmp_path):
    settings = load_settings(_config(tmp_path))
    assert settings.ollama_url == "http://localhost:11434" and settings.ollama_model == "invoice-model"
    assert settings.graph_client_id == CLIENT_ID and settings.graph_authority == "consumers"


def test_without_an_ollama_section_the_local_default_is_used(tmp_path):
    settings = load_settings(_write(tmp_path, {"microsoft": {"client_id": CLIENT_ID}, "invoices": INVOICES}))
    assert settings.ollama_url == "http://127.0.0.1:11434" and settings.ollama_model == "qwen2.5:7b"


def test_the_other_feature_section_does_not_affect_the_invoices(tmp_path):
    assert load_settings(_config(tmp_path, monthly_close={"max_messages": 5})).approver == "Test"


@pytest.mark.parametrize("key", ["ollama", "graph_client_id", "graph_authority"])
def test_shared_values_inside_invoices_are_refused(tmp_path, key):
    with pytest.raises(ValueError, match=f"invoices no admite {key}"):
        load_settings(_config(tmp_path, {**INVOICES, key: "x"}))


@pytest.mark.parametrize("data,error", [
    ({"invoices": None, "teams": {}}, "secciones desconocidas teams"),
    ({"invoices": []}, "invoices debe ser una sección con claves"),
    (["no", "es", "un", "mapa"], "debe ser una sección con claves"),
    ({"ollama": {"url": "http://localhost:11434", "port": 1}, "invoices": INVOICES}, "ollama admite solo"),
])
def test_a_malformed_configuration_is_refused(tmp_path, data, error):
    with pytest.raises(ValueError, match=error):
        load_settings(_write(tmp_path, data))


def test_without_an_invoices_section_nothing_is_guessed(tmp_path):
    with pytest.raises(KeyError, match="invoices"):
        load_settings(_write(tmp_path, {"ollama": OLLAMA}))



def test_attachments_go_to_the_local_data_folder_unless_configured(tmp_path):
    expected = data_root() / "MailInvoiceAgent" / "attachments"
    assert tmp_path in expected.parents  # the redirected data folder, never .local
    assert load_settings(_config(tmp_path)).attachments_dir == expected
    assert MailSettings(CLIENT_ID, tmp_path / "b.xlsx", tmp_path, "Hoja1").attachments_dir == expected
    own = tmp_path / "adjuntos"
    assert load_settings(_config(tmp_path, {**INVOICES, "attachments_dir": str(own)})).attachments_dir == own


def test_remote_ollama_url_is_rejected(tmp_path):
    with pytest.raises(ValueError):
        load_settings(_config(tmp_path, ollama={"url": "http://example.com:11434"}))


def test_local_paths_expand_environment_variables(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    path = _config(tmp_path, {**INVOICES, "backup_dir": "$LOCALAPPDATA/MailInvoiceAgent/Backups"})
    assert load_settings(path).backup_dir == tmp_path / "MailInvoiceAgent" / "Backups"


def test_unset_local_path_environment_variable_fails(tmp_path, monkeypatch):
    monkeypatch.delenv("INVOICE_AGENT_TEST_PATH", raising=False)
    path = _config(tmp_path, {**INVOICES, "backup_dir": "%INVOICE_AGENT_TEST_PATH%/Backups"})
    with pytest.raises(ValueError, match="variable de entorno"):
        load_settings(path)


def test_the_azure_app_id_is_required_with_graph_and_old_keys_are_ignored(tmp_path):
    with pytest.raises(ValueError, match="microsoft.client_id"):
        load_settings(_write(tmp_path, {"invoices": INVOICES}))
    legacy = {**INVOICES, "opera_executable": "opera.exe", "profile_dir": "opera-profile"}
    settings = load_settings(_config(tmp_path, legacy))
    assert settings.graph_client_id == CLIENT_ID and settings.graph_authority == "consumers"


def test_the_azure_authority_is_validated(tmp_path):
    common = _config(tmp_path, microsoft={"client_id": CLIENT_ID, "authority": "common"})
    assert load_settings(common).graph_authority == "common"
    with pytest.raises(ValueError, match="microsoft.authority"):
        load_settings(_config(tmp_path, microsoft={"client_id": CLIENT_ID, "authority": "organizations"}))


def test_excluded_senders_accept_addresses_and_domains(tmp_path):
    from mail_invoices.settings import is_excluded_sender

    data = {**INVOICES, "excluded_senders": ["Invoice+Statements@mail.anthropic.com", "@tienda.example"]}
    rules = load_settings(_config(tmp_path, data)).excluded_senders
    assert rules == ("invoice+statements@mail.anthropic.com", "@tienda.example")
    assert is_excluded_sender("INVOICE+statements@mail.anthropic.com", rules)
    assert is_excluded_sender("ventas@tienda.example", rules)
    assert not is_excluded_sender("ventas@sub.tienda.example", rules)
    assert not is_excluded_sender("facturas@proveedor.example", rules)
    assert load_settings(_config(tmp_path)).excluded_senders == ()
    for bad in (["no-es-correo"], "a@b.example"):
        with pytest.raises(ValueError, match="excluded_senders"):
            load_settings(_config(tmp_path, {**INVOICES, "excluded_senders": bad}))


@pytest.mark.parametrize("invoices,error", [
    ({**INVOICES, "ocr": ["x"]}, "deben ser secciones con claves"),
    ({**INVOICES, "folder_rules": "Salud"}, "deben ser secciones con claves"),
])
def test_invalid_invoice_settings_are_refused(tmp_path, invoices, error):
    with pytest.raises(ValueError, match=error):
        load_settings(_config(tmp_path, invoices))


def test_settings_without_provider_keep_graph(tmp_path):
    settings = load_settings(_config(tmp_path))
    assert settings.provider == "graph" and settings.gmail_client_secrets is None


def test_gmail_settings_do_not_require_the_azure_app(tmp_path):
    gmail = _write(tmp_path, {"invoices": {**INVOICES, "provider": "gmail"}})
    settings = load_settings(gmail)
    assert settings.provider == "gmail" and settings.graph_client_id == ""
    assert settings.gmail_client_secrets.parts[-2:] == ("MailInvoiceAgent", "gmail_client_secret.json")
    custom = load_settings(_write(tmp_path, {"invoices": {
        **INVOICES, "provider": "gmail", "gmail_client_secrets": str(tmp_path / "mine.json")}}))
    assert custom.gmail_client_secrets == tmp_path / "mine.json"


def test_unknown_provider_is_rejected(tmp_path):
    with pytest.raises(ValueError, match="invoices.provider"):
        load_settings(_config(tmp_path, {**INVOICES, "provider": "imap"}))


def test_graph_settings_reject_the_template_placeholder(tmp_path):
    placeholder = _config(tmp_path, microsoft={"client_id": "00000000-0000-0000-0000-000000000000"})
    with pytest.raises(ValueError, match="Application \\(client\\) ID de tu app de Azure"):
        load_settings(placeholder)
