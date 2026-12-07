from __future__ import annotations

import json

import pytest
import yaml

from shared import config_migration as migration
from shared.config import (
    config_path, invoices_view, ledgers_view, legacy_files, load_config, load_secrets, runtime_view,
    secrets_path, statements_view,
)

CLIENT_ID = "11111111-2222-3333-4444-555555555555"
RUNTIME = {
    "ollama_url": "http://127.0.0.1:11434", "ollama_model": "modelo-local", "source": "graph",
    "graph_client_id": CLIENT_ID, "graph_authority": "consumers", "max_messages": 200,
    "folder_scan_verified": True, "owners": [{"name": "Ana"}, {"name": "Luz"}],
    "mailboxes": [{"name": "casa", "provider": "graph", "owner": "titular1"}],
    "merchant_aliases": {"Café X": ["CAFE X"]},
}
STATEMENTS = {"passwords": {"titular1": "CLAVE-UNO", "titular2": "CLAVE-DOS"}, "approved_senders": ["banco@example.test"]}
LEDGERS = [{"owner": "titular1", "suffix": "4444", "name": "Carro", "path": "C:/x.xlsx", "sheet": "Hoja1"}]
SETTINGS = {
    "invoices": {
        "ollama": {"url": "http://127.0.0.1:11434", "model": "modelo-local"},
        "provider": "graph", "graph_client_id": CLIENT_ID, "graph_authority": "consumers",
        "workbook": "C:\\Libros\\Facturas.xlsx", "backup_dir": ".local\\MailInvoiceAgent\\Backups",
        "sheet": "Hoja1", "approver": "Ana", "folder_rules": {"Salud": "Facturas/Salud"},
        "ocr": {"languages": "spa+eng"},
    },
}


def former(runtime=RUNTIME, statements=STATEMENTS, ledgers=LEDGERS, settings=SETTINGS):
    """The four former files; None leaves one out. Returns their contents by name."""
    contents = {"runtime.json": runtime, "statements.json": statements, "credit_ledgers.json": ledgers,
                "settings.yaml": settings}
    for name, path in legacy_files().items():
        if contents[name] is None:
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        text = yaml.safe_dump(contents[name]) if name.endswith(".yaml") else json.dumps(contents[name])
        path.write_text(text, encoding="utf-8")
    return contents


def test_the_preview_lists_the_keys_and_changes_nothing(capsys):
    former()
    before = {path: path.read_bytes() for path in legacy_files().values()}
    assert migration.main([]) == 0
    out = capsys.readouterr().out
    assert "vista previa, sin cambios" in out and "repite con -Apply" in out
    assert "runtime.json: owners -> monthly_close.owners" in out
    assert "runtime.json: graph_client_id -> microsoft.client_id" in out
    assert "statements.json: passwords -> secretos.yaml statement_passwords" in out
    assert "settings.yaml: workbook -> invoices.workbook" in out
    # Names only: no password, address, path or identifier is shown.
    for value in ("CLAVE-UNO", "banco@example.test", "Facturas.xlsx", CLIENT_ID, "Café X"):
        assert value not in out
    assert {path: path.read_bytes() for path in legacy_files().values()} == before
    assert not config_path().exists() and not secrets_path().exists()


def test_apply_writes_both_files_with_the_same_values_and_deletes_the_former_ones(capsys):
    old = former()
    assert migration.main(["--apply"]) == 0
    out = capsys.readouterr().out
    assert "Valores verificados; borrados: runtime.json, statements.json, credit_ledgers.json, settings.yaml." in out
    assert "CLAVE-UNO" not in out and "CLAVE-DOS" not in out
    assert not any(path.exists() for path in legacy_files().values())
    config, secrets = load_config(), load_secrets()
    # The passwords are only in secretos.yaml.
    assert "CLAVE-UNO" not in config_path().read_text(encoding="utf-8")
    assert secrets == {"statement_passwords": STATEMENTS["passwords"]}
    # Each feature reads what it read before; the one Ollama and Azure app are shared.
    assert runtime_view(config) == {key: value for key, value in old["runtime.json"].items() if key != "source"}
    assert statements_view(config, secrets) == STATEMENTS
    assert ledgers_view(config) == LEDGERS
    invoices = dict(SETTINGS["invoices"])
    assert invoices_view(config) == {"invoices": {k: v for k, v in invoices.items() if k != "ollama"}, "ollama": invoices["ollama"]}
    assert config_path().read_text(encoding="utf-8").startswith("# Configuración del agente local")


def test_a_single_former_password_belongs_to_the_first_member():
    former(statements={"password": "CLAVE", "approved_senders": ["banco@example.test"]}, settings=None)
    migration.main(["--apply"])
    assert load_secrets() == {"statement_passwords": {"titular1": "CLAVE"}}


def test_only_some_former_files_migrate_what_there_is():
    former(statements=None, ledgers=None, settings=None)
    assert migration.main(["--apply"]) == 0
    assert set(load_config()) == {"ollama", "microsoft", "monthly_close"} and not secrets_path().exists()


def test_flat_former_invoice_settings_alone_are_migrated_into_a_new_data_folder():
    flat = {key: value for key, value in SETTINGS["invoices"].items() if key != "ollama"}
    former(runtime=None, statements=None, ledgers=None, settings=flat)
    migration.main(["--apply"])
    assert set(load_config()) == {"microsoft", "invoices"} and load_config()["invoices"]["sheet"] == "Hoja1"


@pytest.mark.parametrize("changes,error", [
    ({"runtime": {**RUNTIME, "ollama_model": "otro"}}, "ollama.model es distinto en runtime.json y en settings.yaml"),
    ({"runtime": {**RUNTIME, "graph_client_id": "22222222-2222-3333-4444-555555555555"}}, "microsoft.client_id es distinto"),
    ({"runtime": {**RUNTIME, "source": "browser"}}, "source debe ser graph"),
    ({"statements": {**STATEMENTS, "extra": 1}}, "claves desconocidas extra"),
    ({"statements": {**STATEMENTS, "password": "x", "passwords": {"titular1": "y"}}}, "deja solo una"),
    ({"settings": {**SETTINGS, "teams": {}}}, "secciones desconocidas teams"),
    ({"runtime": ["no", "objeto"]}, "runtime.json debe ser un objeto"),
])
def test_anything_ambiguous_stops_before_writing(changes, error, capsys):
    former(**changes)
    before = {path: path.read_bytes() for path in legacy_files().values()}
    assert migration.main(["--apply"]) == 1
    assert error in capsys.readouterr().err
    assert {path: path.read_bytes() for path in legacy_files().values()} == before
    assert not config_path().exists() and not secrets_path().exists()


def test_an_existing_configuration_is_never_overwritten(capsys):
    former()
    config_path().write_text("ollama: {}\n", encoding="utf-8")
    assert migration.main(["--apply"]) == 1
    assert "no se sobrescribe" in capsys.readouterr().err
    assert config_path().read_text(encoding="utf-8") == "ollama: {}\n"
    assert all(path.exists() for path in legacy_files().values())


def test_without_former_files_there_is_nothing_to_migrate(capsys):
    assert migration.main([]) == 1
    assert "No hay archivos de configuración anteriores" in capsys.readouterr().err


def test_a_written_file_that_reads_differently_keeps_the_former_files(monkeypatch, capsys):
    former()
    real = migration.render
    monkeypatch.setattr(migration, "render", lambda header, sections: real(header, sections).replace("200", "201"))
    assert migration.main(["--apply"]) == 1
    assert "no dan los mismos valores" in capsys.readouterr().err
    assert all(path.exists() for path in legacy_files().values())
    assert not config_path().exists() and not secrets_path().exists()
    assert not list(config_path().parent.glob("*.nuevo"))
