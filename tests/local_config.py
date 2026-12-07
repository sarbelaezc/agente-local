"""Write a test's configuration files in its data folder (AGENTE_LOCAL_DATA, see conftest)."""
from __future__ import annotations

from pathlib import Path

import yaml

from shared.config import config_path, secrets_path

# Monthly close settings that the shared sections hold, as the close reads them.
SHARED = {
    "ollama_url": ("ollama", "url"), "ollama_model": ("ollama", "model"),
    "graph_client_id": ("microsoft", "client_id"), "graph_authority": ("microsoft", "authority"),
}


def _read(path: Path) -> dict:
    return (yaml.safe_load(path.read_text(encoding="utf-8")) or {}) if path.is_file() else {}


def _write(path: Path, data: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return path


def update_config(**sections: dict) -> Path:
    """Replace whole sections of configuracion.yaml, keeping the others."""
    return _write(config_path(), {**_read(config_path()), **sections})


def write_close_settings(settings: dict, **close_keys: object) -> Path:
    """The monthly close settings as the close reads them (ollama_url, graph_client_id…).

    The shared keys go to their sections; the rest, plus close_keys (statement_senders,
    credit_ledgers…), to monthly_close, which is replaced.
    """
    config = _read(config_path())
    monthly = {}
    for key, value in settings.items():
        if key in SHARED:
            section, name = SHARED[key]
            config.setdefault(section, {})[name] = value
        else:
            monthly[key] = value
    config["monthly_close"] = {**monthly, **close_keys}
    return _write(config_path(), config)


def update_close(**keys: object) -> Path:
    """Add or replace keys of the monthly_close section only."""
    config = _read(config_path())
    config["monthly_close"] = {**config.get("monthly_close", {}), **keys}
    return _write(config_path(), config)


def write_invoices(invoices: dict, ollama: dict | None = None, microsoft: dict | None = None) -> Path:
    """The invoices section, and the shared sections when given."""
    config = _read(config_path())
    config["invoices"] = invoices
    if ollama is not None:
        config["ollama"] = ollama
    if microsoft is not None:
        config["microsoft"] = microsoft
    return _write(config_path(), config)


def write_secrets(statement_passwords: dict) -> Path:
    return _write(secrets_path(), {"statement_passwords": statement_passwords})
