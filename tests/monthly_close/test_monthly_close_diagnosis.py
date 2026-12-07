from __future__ import annotations

import subprocess
import sys

import pytest

from monthly_close import diagnosis, gmail_client, graph_client, runtime_config
from monthly_close import main as app
from monthly_close.diagnosis import first_missing
from monthly_close.store import Store
from shared.config import ConfigMissing, config_path, legacy_files
from tests.local_config import write_close_settings

CLIENT_ID = "11111111-2222-3333-4444-555555555555"
PLACEHOLDER = "00000000-0000-0000-0000-000000000000"
SETTINGS = {
    "ollama_url": "http://127.0.0.1:11434", "ollama_model": "local-test",
    "graph_client_id": CLIENT_ID, "max_messages": 50, "folder_scan_verified": True,
}
GMAIL_BOX = {"name": "personal", "provider": "gmail", "owner": "titular1", "verified": True}


def configure(data_dir, preferences, settings=None, files=("graph_token_cache.bin",), step_zero=True):
    """The configuration, session files in the data folder and, optionally, step zero answered."""
    write_close_settings(settings or SETTINGS)
    for name in files:
        (data_dir / name).write_text("{}", encoding="utf-8")
    if step_zero:
        Store(data_dir / "close.sqlite3").configure(preferences.to_dict())


def answering(found):
    return lambda url, model: found


def test_complete_configuration_has_nothing_missing(tmp_path, preferences):
    asked = []
    configure(tmp_path, preferences, files=[graph_client.CACHE_NAME])

    def ollama(url, model):
        asked.append((url, model))
        return True

    assert first_missing(tmp_path, ollama) is None
    assert asked == [("http://127.0.0.1:11434", "local-test")]


def test_the_ollama_step_can_be_skipped(tmp_path, preferences):
    configure(tmp_path, preferences, files=[graph_client.CACHE_NAME])

    def never(url, model):
        raise AssertionError("Ollama no debe consultarse")

    assert first_missing(tmp_path, answering(None)).what == "Ollama activo"
    assert first_missing(tmp_path, never, check_ollama=False) is None


def test_without_the_configuration_the_first_step_is_the_installation(tmp_path):
    missing = first_missing(tmp_path, answering(True))
    assert "configuracion.yaml" in missing.what
    assert missing.anchor == "1-requisitos-e-instalación"


@pytest.mark.parametrize("name", ["runtime.json", "statements.json", "credit_ledgers.json", "settings.yaml"])
def test_with_the_former_files_the_first_step_is_the_migration(tmp_path, name):
    former = legacy_files()[name]
    former.parent.mkdir(parents=True, exist_ok=True)
    former.write_text("{}", encoding="utf-8")
    missing = first_missing(tmp_path, answering(True))
    assert "migrate-config" in missing.next_step and missing.anchor == "migrar-la-configuración-anterior"
    # The household is not guessed either: opening the database would not match it.
    with pytest.raises(ConfigMissing, match="migrate-config"):
        runtime_config.open_store(tmp_path)


@pytest.mark.parametrize("client_id", [None, PLACEHOLDER, "no-es-un-id"])
def test_a_graph_mailbox_needs_the_azure_client_id(tmp_path, preferences, client_id):
    settings = {k: v for k, v in SETTINGS.items() if k != "graph_client_id"}
    configure(tmp_path, preferences, {**settings, **({"graph_client_id": client_id} if client_id else {})})
    missing = first_missing(tmp_path, answering(True))
    assert "microsoft.client_id" in missing.what
    assert missing.anchor == "4-app-de-microsoft-outlook"


def test_a_gmail_only_close_does_not_need_the_azure_app(tmp_path, preferences):
    settings = {**SETTINGS, "graph_client_id": PLACEHOLDER, "mailboxes": [GMAIL_BOX]}
    configure(tmp_path, preferences, settings, files=["gmail_client_secret.json", "gmail_token_personal.json"])
    assert first_missing(tmp_path, answering(True)) is None


def test_a_gmail_mailbox_needs_its_google_client_file(tmp_path, preferences):
    configure(tmp_path, preferences, {**SETTINGS, "mailboxes": [GMAIL_BOX]}, files=["gmail_token_personal.json"])
    missing = first_missing(tmp_path, answering(True))
    assert "gmail_client_secret.json" in missing.what
    assert missing.anchor == "5-cliente-de-google-gmail"


def test_every_mailbox_needs_its_saved_session(tmp_path, preferences):
    outlook = {"name": "casa", "provider": "graph", "owner": "titular1"}
    settings = {**SETTINGS, "owners": [{"name": "Ana"}, {"name": "Luis"}], "mailboxes": [outlook, {**GMAIL_BOX, "owner": "titular2"}]}
    configure(tmp_path, preferences, settings, files=[graph_client.CACHE_NAME, "gmail_client_secret.json"])
    missing = first_missing(tmp_path, answering(True))
    assert "personal" in missing.what and "login -Mailbox personal" in missing.next_step
    assert missing.anchor == "6-cierre-mensual-monthly_close-y-paso-0"


def test_step_zero_must_be_answered(tmp_path, preferences):
    configure(tmp_path, preferences, files=[graph_client.CACHE_NAME], step_zero=False)
    missing = first_missing(tmp_path, answering(True))
    assert "paso 0" in missing.what
    assert missing.anchor == "6-cierre-mensual-monthly_close-y-paso-0"


def test_approved_senders_are_required(tmp_path, make_preferences):
    configure(tmp_path, make_preferences(approved_senders=[]), files=[graph_client.CACHE_NAME])
    missing = first_missing(tmp_path, answering(True))
    assert "remitentes" in missing.what
    assert missing.anchor == "6-cierre-mensual-monthly_close-y-paso-0"


def test_an_unverified_mailbox_is_named_with_its_key(tmp_path, preferences):
    configure(tmp_path, preferences, {**SETTINGS, "folder_scan_verified": False}, files=[graph_client.CACHE_NAME])
    missing = first_missing(tmp_path, answering(True))
    assert "folder_scan_verified" in missing.what and "principal" in missing.what
    assert missing.anchor == "6-cierre-mensual-monthly_close-y-paso-0"


@pytest.mark.parametrize("found,text", [(None, "Ollama activo"), (False, "local-test")])
def test_ollama_must_answer_and_have_the_model(tmp_path, preferences, found, text):
    configure(tmp_path, preferences, files=[graph_client.CACHE_NAME])
    missing = first_missing(tmp_path, answering(found))
    assert text in missing.what
    assert missing.anchor == "2-ollama"


def test_diagnosis_never_contacts_a_mailbox(tmp_path, preferences, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("el diagnostico no debe abrir un cliente de correo")

    # Where they are defined and every module that imports them by name.
    for module in (graph_client, app):
        monkeypatch.setattr(module, "GraphClient", forbidden)
        monkeypatch.setattr(module, "silent_token", forbidden)
    for module in (gmail_client, app):
        monkeypatch.setattr(module, "GmailClient", forbidden)
    monkeypatch.setattr(gmail_client, "silent_token", forbidden)
    monkeypatch.setattr(app.gmail_client, "interactive_login", forbidden)
    for module in (diagnosis, runtime_config):
        for name in ("GraphClient", "GmailClient", "silent_token"):
            assert not hasattr(module, name)
    configure(tmp_path, preferences, files=[graph_client.CACHE_NAME])
    assert first_missing(tmp_path, answering(True)) is None


def test_custom_household_owners_own_the_mailboxes(tmp_path, preferences):
    from monthly_close.domain import OWNERS
    box = {"name": "casa", "provider": "graph", "owner": "titular1"}
    settings = {**SETTINGS, "owners": [{"name": "Ana"}, {"name": "Luis"}], "mailboxes": [
        box, {"name": "luis", "provider": "graph", "owner": "titular2", "origin": "outlook.com/luis",
              "token_cache": "otro.bin"},
    ]}
    configure(tmp_path, preferences, settings, files=[graph_client.CACHE_NAME, "otro.bin"])
    OWNERS.clear()
    OWNERS["titular1"] = "Titular 1"  # as a fresh process starts: only the default member
    assert first_missing(tmp_path, answering(True)) is None


def test_an_invalid_owners_list_stops_with_its_own_error(tmp_path, preferences):
    configure(tmp_path, preferences, {**SETTINGS, "owners": "mal"})
    with pytest.raises(ValueError, match="owners"):
        first_missing(tmp_path, answering(True))


def test_unreadable_saved_answers_are_not_reported_as_missing_step_zero(tmp_path, preferences):
    import sqlite3
    configure(tmp_path, preferences, files=[graph_client.CACHE_NAME])
    with sqlite3.connect(tmp_path / "close.sqlite3") as db:
        db.execute("UPDATE settings SET value='no es json' WHERE id=1")
    with pytest.raises(ValueError):
        first_missing(tmp_path, answering(True))


def test_has_preferences_tells_saved_step_zero_without_reading_it(tmp_path, preferences):
    store = Store(tmp_path / "close.sqlite3")
    assert store.has_preferences() is False
    store.configure(preferences.to_dict())
    assert store.has_preferences() is True


def test_the_diagnosis_does_not_import_the_command_line_module():
    code = "import sys, monthly_close.diagnosis; print('monthly_close.main' in sys.modules)"
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
    assert result.stdout.strip() == "False", result.stderr


def test_check_config_without_the_configuration_names_the_first_step_and_creates_no_data(tmp_path, monkeypatch, capsys):
    data = tmp_path / "datos"
    data.mkdir()
    monkeypatch.setattr(sys, "argv", ["monthly-close", "check-config", "--data-dir", str(data)])
    with pytest.raises(SystemExit) as stopped:
        app.main()
    assert stopped.value.code == 1
    captured = capsys.readouterr()
    assert "configuracion.yaml" in captured.err and "configuracion.example.yaml" in captured.err
    assert not (data / "close.sqlite3").exists() and not config_path().exists()
    # Only the run log the command line always writes.
    created = sorted(path.relative_to(data) for path in data.rglob("*"))
    assert [path.parts[0] for path in created] == ["logs", "logs"]
    assert created[1].name.endswith("-check-config.log")
