from __future__ import annotations

import pytest

from shared import config
from shared.config import (
    ConfigMissing, config_path, invoices_view, ledgers_view, load_config, load_secrets,
    ollama_settings, runtime_view, secrets_path, statements_view,
)

CONFIG = {
    "ollama": {"url": "http://127.0.0.1:11434", "model": "modelo"},
    "microsoft": {"client_id": "id-app", "authority": "common"},
    "monthly_close": {
        "max_messages": 5, "owners": [{"name": "Ana"}],
        "statement_senders": ["banco@example.test"], "credit_ledgers": [{"suffix": "1234"}],
    },
    "invoices": {"workbook": "libro.xlsx", "sheet": "Hoja1"},
}


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_without_a_configuration_the_message_says_how_to_create_it():
    with pytest.raises(ConfigMissing, match="configuracion.example.yaml"):
        load_config()
    assert load_secrets() == {}


@pytest.mark.parametrize("text,error", [
    ("- uno\n", "debe ser una sección con claves"),
    ("ollama: {url: [\n", "no es YAML válido"),
    ("teams: {}\n", "secciones desconocidas teams"),
    ("invoices: texto\n", "invoices debe ser una sección con claves"),
    ("ollama: {url: x, host: y}\n", "ollama admite solo"),
    ("microsoft: {client_id: x, secret: y}\n", "microsoft admite solo"),
])
def test_a_malformed_configuration_is_refused(text, error):
    write(config_path(), text)
    with pytest.raises(ValueError, match=error):
        load_config()



def test_a_malformed_secrets_file_names_the_line_but_never_shows_a_password():
    write(secrets_path(), 'statement_passwords:\n  banco: "s3cr3t-valor\n')
    with pytest.raises(ValueError, match=r"secretos.yaml no es YAML válido \(línea \d+\)\.") as error:
        load_secrets()
    assert "s3cr3t" not in str(error.value)
    assert error.value.__cause__ is None and error.value.__suppress_context__


def test_empty_sections_are_empty_and_secrets_hold_only_the_statement_passwords():
    write(config_path(), "monthly_close:\n")
    assert load_config() == {"monthly_close": {}}
    write(secrets_path(), "token: x\n")
    with pytest.raises(ValueError, match="secciones desconocidas token"):
        load_secrets()


@pytest.mark.parametrize("section,error", [
    ({"url": "http://192.0.2.1:11434"}, "local"),
    ({"model": ""}, "ollama.model"),
])
def test_the_shared_ollama_must_be_local_and_name_a_model(section, error):
    with pytest.raises(ValueError, match=error):
        ollama_settings({"ollama": section})


def test_each_feature_sees_its_section_with_the_shared_values():
    assert ollama_settings({}) == ("http://127.0.0.1:11434", "qwen2.5:7b")
    assert runtime_view(CONFIG) == {
        "max_messages": 5, "owners": [{"name": "Ana"}],
        "ollama_url": "http://127.0.0.1:11434", "ollama_model": "modelo",
        "graph_client_id": "id-app", "graph_authority": "common",
    }
    assert statements_view(CONFIG, {"statement_passwords": {"titular1": "x"}}) == {
        "approved_senders": ["banco@example.test"], "passwords": {"titular1": "x"},
    }
    assert statements_view({"monthly_close": {}}, {}) is None
    assert ledgers_view(CONFIG) == [{"suffix": "1234"}] and ledgers_view({}) is None
    assert invoices_view(CONFIG) == {
        "invoices": {"workbook": "libro.xlsx", "sheet": "Hoja1", "graph_client_id": "id-app", "graph_authority": "common"},
        "ollama": CONFIG["ollama"],
    }
    assert invoices_view({"ollama": {}}) is None


def test_the_launcher_reads_the_ollama_url_and_model(capsys):
    write(config_path(), "ollama: {url: 'http://localhost:11434/', model: modelo}\n")
    assert config.main(["ollama"]) == 0
    assert capsys.readouterr().out.splitlines() == ["http://localhost:11434", "modelo"]
    assert config.main(["otra"]) == 2
    config_path().unlink()
    assert config.main(["ollama"]) == 1
    assert "Detenido: Falta" in capsys.readouterr().err
