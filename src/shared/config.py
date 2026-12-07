"""The local configuration: one file for every feature and one for secrets, in the data folder.

``configuracion.yaml`` holds what a person configures, with comments, in four sections:
``ollama`` and ``microsoft`` (shared by both features: one Ollama and one Azure app),
``monthly_close`` and ``invoices``. ``secretos.yaml`` holds only the passwords of the bank
statement PDFs, so the file that is opened to edit settings never shows them.

Each feature reads the view of these files it understands (``runtime_view``,
``statements_view``, ``ledgers_view``, ``invoices_view``); the migration from the former
files checks its result through the same views, so what it verifies is what runs.
"""
from __future__ import annotations

import sys
from pathlib import Path

import yaml

from shared.local_model import validate_local_url
from shared.storage import REPO_ROOT, data_root

CONFIG_FILE = "configuracion.yaml"
SECRETS_FILE = "secretos.yaml"
SECTIONS = ("ollama", "microsoft", "monthly_close", "invoices")
SECRET_KEYS = ("statement_passwords",)
OLLAMA_KEYS = {"url", "model"}
MICROSOFT_KEYS = {"client_id", "authority"}
DEFAULT_OLLAMA_URL = "http://127.0.0.1:11434"
DEFAULT_OLLAMA_MODEL = "qwen2.5:7b"
# Monthly close keys that the former statements.json and credit_ledgers.json held.
STATEMENT_SENDERS = "statement_senders"
CREDIT_LEDGERS = "credit_ledgers"
# The invoices' former settings lived in the project, not in the data folder.
FORMER_SETTINGS = REPO_ROOT / "config" / "settings.yaml"


class ConfigMissing(ValueError):
    """configuracion.yaml does not exist; the message says whether to migrate or to create it."""


def config_path(folder: Path | None = None) -> Path:
    return (folder or data_root()) / CONFIG_FILE


def secrets_path(folder: Path | None = None) -> Path:
    return (folder or data_root()) / SECRETS_FILE


def legacy_files(folder: Path | None = None) -> dict[str, Path]:
    """The former configuration files that migrate-config replaces, by name."""
    close = (folder or data_root()) / "MonthlyCloseAgent"
    return {
        "runtime.json": close / "runtime.json",
        "statements.json": close / "statements.json",
        "credit_ledgers.json": close / "credit_ledgers.json",
        "settings.yaml": FORMER_SETTINGS,
    }


def existing_legacy_files(folder: Path | None = None) -> list[Path]:
    return [path for path in legacy_files(folder).values() if path.is_file()]


def missing_message(folder: Path | None = None) -> str:
    path = config_path(folder)
    if existing_legacy_files(folder):
        return (
            f"Falta {path}: la configuración ahora está en un solo archivo. Tus archivos anteriores "
            "siguen ahí; ejecuta .\\scripts\\agente-local.ps1 migrate-config para ver el cambio y "
            "repítelo con -Apply (docs/configuracion.md#migrar-la-configuración-anterior)."
        )
    return (
        f"Falta {path}: copia config\\configuracion.example.yaml a esa ruta y complétalo "
        "(docs/configuracion.md#1-requisitos-e-instalación)."
    )


def read_yaml(path: Path) -> dict:
    """A YAML file whose top level is a mapping; an empty file is an empty mapping."""
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ValueError(f"{path.name} no es YAML válido: {exc}") from exc
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError(f"{path.name} debe ser una sección con claves.")
    return raw


def _sections(raw: dict, allowed: tuple[str, ...], name: str) -> dict:
    unknown = sorted(str(key) for key in set(raw) - set(allowed))
    if unknown:
        raise ValueError(f"{name}: secciones desconocidas {', '.join(unknown)}; admite {', '.join(allowed)}.")
    return raw


def load_config(folder: Path | None = None) -> dict:
    """configuracion.yaml, with every present section a mapping; stops when it is missing."""
    return load_config_file(config_path(folder))


def load_config_file(path: Path) -> dict:
    """The configuration file at path (configuracion.yaml unless a command names another)."""
    if not path.is_file():
        raise ConfigMissing(missing_message(path.parent) if path.name == CONFIG_FILE else f"Falta {path}.")
    raw = _sections(read_yaml(path), SECTIONS, CONFIG_FILE)
    for name in SECTIONS:
        if name in raw and raw[name] is None:
            raw[name] = {}
        if name in raw and not isinstance(raw[name], dict):
            raise ValueError(f"{CONFIG_FILE}: {name} debe ser una sección con claves.")
    for name, keys in (("ollama", OLLAMA_KEYS), ("microsoft", MICROSOFT_KEYS)):
        unknown = sorted(str(key) for key in set(raw.get(name, {})) - keys)
        if unknown:
            raise ValueError(f"{CONFIG_FILE}: {name} admite solo {', '.join(sorted(keys))}.")
    return raw


def load_secrets(folder: Path | None = None) -> dict:
    """secretos.yaml; none when it does not exist. Its values are never printed."""
    path = secrets_path(folder)
    if not path.is_file():
        return {}
    raw = _sections(read_yaml(path), SECRET_KEYS, SECRETS_FILE)
    return raw


def ollama_settings(config: dict) -> tuple[str, str]:
    """The local Ollama both features use: its URL (only a local address) and model."""
    section = config.get("ollama", {})
    url = validate_local_url(str(section.get("url", DEFAULT_OLLAMA_URL)))
    model = section.get("model", DEFAULT_OLLAMA_MODEL)
    if not isinstance(model, str) or not model.strip():
        raise ValueError(f"{CONFIG_FILE}: ollama.model debe ser el nombre de un modelo.")
    return url, model


# ---- the view each feature reads


def runtime_view(config: dict) -> dict:
    """The monthly close settings: its section plus the shared Ollama and Azure app."""
    section = {
        key: value for key, value in config.get("monthly_close", {}).items()
        if key not in (STATEMENT_SENDERS, CREDIT_LEDGERS)
    }
    renamed = (
        ("ollama", "url", "ollama_url"), ("ollama", "model", "ollama_model"),
        ("microsoft", "client_id", "graph_client_id"), ("microsoft", "authority", "graph_authority"),
    )
    for name, key, target in renamed:
        if key in config.get(name, {}):
            section[target] = config[name][key]
    return section


def statements_view(config: dict, secrets: dict) -> dict | None:
    """Statement senders and passwords; None when statements are not configured at all."""
    view = {}
    if STATEMENT_SENDERS in config.get("monthly_close", {}):
        view["approved_senders"] = config["monthly_close"][STATEMENT_SENDERS]
    if "statement_passwords" in secrets:
        view["passwords"] = secrets["statement_passwords"]
    return view or None


def ledgers_view(config: dict) -> list | None:
    """The credit payment registers; None when none is configured."""
    return config.get("monthly_close", {}).get(CREDIT_LEDGERS)


def invoices_view(config: dict) -> dict | None:
    """The invoice settings: its section plus the shared Ollama and Azure app; None without it."""
    if "invoices" not in config:
        return None
    section = dict(config["invoices"])
    for key, target in (("client_id", "graph_client_id"), ("authority", "graph_authority")):
        if key in config.get("microsoft", {}):
            section[target] = config["microsoft"][key]
    view = {"invoices": section}
    if "ollama" in config:
        view["ollama"] = dict(config["ollama"])
    return view


def main(argv: list[str] | None = None) -> int:
    """For the launcher: print the Ollama URL and model, one per line."""
    arguments = sys.argv[1:] if argv is None else argv
    if arguments != ["ollama"]:
        print("Uso: python -m shared.config ollama", file=sys.stderr)
        return 2
    try:
        url, model = ollama_settings(load_config())
    except ValueError as exc:
        print(f"Detenido: {exc}", file=sys.stderr)
        return 1
    print(url)
    print(model)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
