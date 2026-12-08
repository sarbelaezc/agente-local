"""The local configuration: one file for every feature and one for secrets, in the data folder.

``configuracion.yaml`` holds what a person configures, with comments, in four sections:
``ollama`` and ``microsoft`` (shared by both features: one Ollama and one Azure app),
``monthly_close`` and ``invoices``. ``secretos.yaml`` holds only the passwords of the bank
statement PDFs, so the file that is opened to edit settings never shows them.

Each feature reads the view of these files it understands: ``runtime_view``,
``statements_view``, ``ledgers_view`` and ``invoices_view``.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

import yaml

from shared.local_model import validate_local_url
from shared.storage import data_root

CONFIG_FILE = "configuracion.yaml"
SECRETS_FILE = "secretos.yaml"
SECTIONS = ("ollama", "microsoft", "monthly_close", "invoices")
SECRET_KEYS = ("statement_passwords",)
OLLAMA_KEYS = {"url", "model"}
MICROSOFT_KEYS = {"client_id", "authority"}
AZURE_AUTHORITIES = frozenset({"consumers", "common"})
AZURE_CLIENT_ID = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
# Value the Azure app template ships with; it never identifies a real app.
PLACEHOLDER_CLIENT_ID = "00000000-0000-0000-0000-000000000000"
DEFAULT_OLLAMA_URL = "http://127.0.0.1:11434"
DEFAULT_OLLAMA_MODEL = "qwen2.5:7b"
# Optional keys of the monthly_close section that each feature view leaves out or exposes.
STATEMENT_SENDERS = "statement_senders"
CREDIT_LEDGERS = "credit_ledgers"


class ConfigMissing(ValueError):
    """configuracion.yaml does not exist; the message says how to create it."""


def config_path() -> Path:
    return data_root() / CONFIG_FILE


def secrets_path() -> Path:
    return data_root() / SECRETS_FILE


def read_yaml(path: Path, *, quote_errors: bool = True) -> dict:
    """A YAML file whose top level is a mapping; an empty file is an empty mapping.

    A PyYAML error quotes the line that failed; ``quote_errors=False`` gives only its
    number, for a file whose lines hold secrets.
    """
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        if quote_errors:
            raise ValueError(f"{path.name} no es YAML válido: {exc}") from exc
        mark = getattr(exc, "problem_mark", None)
        where = f" (línea {mark.line + 1})" if mark is not None else ""
        raise ValueError(f"{path.name} no es YAML válido{where}.") from None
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


def load_config() -> dict:
    """configuracion.yaml, with every present section a mapping; stops when it is missing."""
    return load_config_file(config_path())


def load_config_file(path: Path) -> dict:
    """The configuration file at path (configuracion.yaml unless a command names another)."""
    if not path.is_file():
        raise ConfigMissing(
            f"Falta {path}: copia config\\configuracion.example.yaml a esa ruta y complétalo "
            "(docs/configuracion.md#1-requisitos-e-instalación)."
        )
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


def load_secrets() -> dict:
    """secretos.yaml; none when it does not exist. Its values are never printed."""
    path = secrets_path()
    if not path.is_file():
        return {}
    raw = _sections(read_yaml(path, quote_errors=False), SECRET_KEYS, SECRETS_FILE)
    return raw


def is_azure_client_id(value: object) -> bool:
    """Whether value is a real Application (client) ID, not the template placeholder."""
    return isinstance(value, str) and value != PLACEHOLDER_CLIENT_ID and AZURE_CLIENT_ID.fullmatch(value) is not None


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
    """The monthly close settings: its section plus the shared Azure app (Ollama: ollama_settings)."""
    section = {
        key: value for key, value in config.get("monthly_close", {}).items()
        if key not in (STATEMENT_SENDERS, CREDIT_LEDGERS)
    }
    renamed = (("microsoft", "client_id", "graph_client_id"), ("microsoft", "authority", "graph_authority"))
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


def invoices_view(config: dict) -> dict:
    """The invoices section plus the shared Azure app (Ollama: ollama_settings)."""
    section = dict(config.get("invoices", {}))
    for key, target in (("client_id", "graph_client_id"), ("authority", "graph_authority")):
        if key in config.get("microsoft", {}):
            section[target] = config["microsoft"][key]
    return section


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
