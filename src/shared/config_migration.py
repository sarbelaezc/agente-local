"""migrate-config: move the former configuration files into configuracion.yaml and secretos.yaml.

The former files were runtime.json, statements.json and credit_ledgers.json of the
monthly close and config/settings.yaml of the invoices. Without ``--apply`` it only
lists which key goes where, by name. With it, the new files are written, read back and
compared, through the views each feature reads, with what the former files gave; only
when every value matches are they put in place and the former files deleted. Values,
which include the statement passwords, are never printed.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import yaml

from shared.config import (
    CREDIT_LEDGERS, SECRETS_FILE, STATEMENT_SENDERS, config_path, invoices_view,
    ledgers_view, legacy_files, load_config_file, read_yaml, runtime_view, secrets_path,
    statements_view,
)

# Former keys that now live once, in the shared sections.
SHARED = {
    "ollama_url": ("ollama", "url"), "ollama_model": ("ollama", "model"),
    "graph_client_id": ("microsoft", "client_id"), "graph_authority": ("microsoft", "authority"),
}
STATEMENT_FORMER_KEYS = {"passwords", "approved_senders", "password"}
# Statements' single former password belonged to the first household member.
FIRST_OWNER = "titular1"
CONFIG_HEADER = (
    "# Configuración del agente local: las dos funcionalidades (docs/configuracion.md).\n"
    "# Las contraseñas de los extractos van en secretos.yaml, nunca aquí.\n"
)
SECRETS_HEADER = (
    "# Secretos del agente local: solo las contraseñas de los PDF de extractos.\n"
    "# No lo copies ni lo compartas; Git lo ignora.\n"
)
SECTION_NOTES = {
    "ollama": "Ollama local que usan las dos funcionalidades.",
    "microsoft": "La app de Azure que comparten el cierre (Mail.Read) y las facturas (Mail.ReadWrite).",
    "monthly_close": "Cierre mensual: buzones, titulares, alias de comercios, extractos y créditos.",
    "invoices": "Facturas: buzón, libro de Excel, OCR y reglas de carpetas.",
}


@dataclass
class MigrationPlan:
    config: dict = field(default_factory=dict)
    secrets: dict = field(default_factory=dict)
    moves: list[str] = field(default_factory=list)  # "file: key -> new place", names only
    sources: list[Path] = field(default_factory=list)
    expected: dict = field(default_factory=dict)  # each feature's view, from the former files


def _read_former(path: Path) -> object:
    if path.suffix == ".json":
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise ValueError(f"{path.name} no es JSON válido: {exc}") from exc
    return read_yaml(path)


def _mapping(value: object, name: str) -> dict:
    if not isinstance(value, dict):
        raise ValueError(f"{name} debe ser un objeto con claves.")
    return value


class _Shared:
    """The shared sections, each value taken once; two different values stop the migration."""

    def __init__(self, plan: MigrationPlan) -> None:
        self.plan = plan
        self.values: dict[tuple[str, str], tuple[object, str]] = {}

    def put(self, section: str, key: str, value: object, origin: str, former_key: str) -> None:
        previous = self.values.get((section, key))
        if previous is not None and previous[0] != value:
            raise ValueError(
                f"{section}.{key} es distinto en {previous[1]} y en {origin}: las dos funcionalidades "
                "usan el mismo valor; iguálalos y repite."
            )
        self.values[(section, key)] = (value, origin)
        self.plan.config.setdefault(section, {})[key] = value
        self.plan.moves.append(f"{origin}: {former_key} -> {section}.{key}")


def _monthly_close(plan: MigrationPlan, shared: _Shared, runtime: dict) -> dict:
    if runtime.get("source", "graph") != "graph":
        raise ValueError("runtime.json: source debe ser graph; el lector por navegador ya no existe.")
    section = {}
    for key, value in runtime.items():
        if key in SHARED:
            shared.put(*SHARED[key], value, "runtime.json", key)
        elif key != "source":
            section[key] = value
            plan.moves.append(f"runtime.json: {key} -> monthly_close.{key}")
    return section


def _statements(plan: MigrationPlan, statements: dict, section: dict) -> None:
    unknown = sorted(set(statements) - STATEMENT_FORMER_KEYS)
    if unknown:
        raise ValueError(f"statements.json: claves desconocidas {', '.join(unknown)}; no se migra nada.")
    if "approved_senders" in statements:
        section[STATEMENT_SENDERS] = statements["approved_senders"]
        plan.moves.append(f"statements.json: approved_senders -> monthly_close.{STATEMENT_SENDERS}")
    passwords = dict(_mapping(statements.get("passwords", {}), "statements.json: passwords"))
    if "password" in statements:
        if FIRST_OWNER in passwords:
            raise ValueError(f"statements.json tiene password y passwords.{FIRST_OWNER}: deja solo una.")
        passwords = {FIRST_OWNER: statements["password"], **passwords}
    if passwords or "passwords" in statements:
        plan.secrets["statement_passwords"] = passwords
        plan.moves.append(f"statements.json: passwords -> {SECRETS_FILE} statement_passwords")


def _invoices(plan: MigrationPlan, shared: _Shared, settings: dict) -> dict:
    unified = "invoices" in settings
    section = dict(_mapping(settings["invoices"], "settings.yaml: invoices") if unified else settings)
    extra = sorted(set(settings) - {"invoices", "ollama"}) if unified else []
    if extra:
        raise ValueError(f"settings.yaml: secciones desconocidas {', '.join(extra)}; no se migra nada.")
    ollama = section.pop("ollama", None)
    if ollama is None and unified:
        ollama = settings.get("ollama")
    for key, value in _mapping(ollama or {}, "settings.yaml: ollama").items():
        if key not in ("url", "model"):
            raise ValueError(f"settings.yaml: ollama.{key} no existe; no se migra nada.")
        shared.put("ollama", key, value, "settings.yaml", f"ollama.{key}")
    for key in ("graph_client_id", "graph_authority"):
        if key in section:
            shared.put(*SHARED[key], section.pop(key), "settings.yaml", key)
    for key in section:
        plan.moves.append(f"settings.yaml: {key} -> invoices.{key}")
    return section


def plan_migration(folder: Path | None = None) -> MigrationPlan:
    """What the migration would write, from the former files; nothing is written."""
    for target in (config_path(folder), secrets_path(folder)):
        if target.exists():
            raise ValueError(f"Ya existe {target}; no se sobrescribe. Revisa a mano qué falta en él.")
    former = {name: path for name, path in legacy_files(folder).items() if path.is_file()}
    if not former:
        raise ValueError("No hay archivos de configuración anteriores que migrar.")
    plan = MigrationPlan(sources=list(former.values()))
    shared = _Shared(plan)
    raw = {name: _read_former(path) for name, path in former.items()}
    monthly: dict | None = None
    if "runtime.json" in raw:
        monthly = _monthly_close(plan, shared, _mapping(raw["runtime.json"], "runtime.json"))
    if "statements.json" in raw:
        monthly = monthly if monthly is not None else {}
        _statements(plan, _mapping(raw["statements.json"], "statements.json"), monthly)
    if "credit_ledgers.json" in raw:
        monthly = monthly if monthly is not None else {}
        monthly[CREDIT_LEDGERS] = raw["credit_ledgers.json"]
        plan.moves.append(f"credit_ledgers.json: (lista) -> monthly_close.{CREDIT_LEDGERS}")
    invoices = None
    if "settings.yaml" in raw:
        invoices = _invoices(plan, shared, _mapping(raw["settings.yaml"], "settings.yaml"))
    if monthly is not None:
        plan.config["monthly_close"] = monthly
    if invoices is not None:
        plan.config["invoices"] = invoices
    plan.expected = _former_views(raw, plan.config)
    return plan


def _former_views(raw: dict, config: dict) -> dict:
    """What each feature read from the former files, in the shape of its view now.

    Built from the former files, not from the new configuration, so the comparison after
    writing proves that every former key keeps its value. The shared Ollama and Azure
    app are the only values a feature may gain, from the other feature's file.
    """
    shared = {
        former: config[section][key] for former, (section, key) in SHARED.items()
        if key in config.get(section, {})
    }
    runtime = raw.get("runtime.json", {})
    monthly = None
    if "monthly_close" in config:
        monthly = {key: value for key, value in runtime.items() if key != "source"} | shared
    statements = None
    if "statements.json" in raw:
        former = raw["statements.json"]
        statements = {}
        if "approved_senders" in former:
            statements["approved_senders"] = former["approved_senders"]
        passwords = dict(former.get("passwords", {}))
        if "password" in former:
            passwords[FIRST_OWNER] = former["password"]
        if passwords or "passwords" in former:
            statements["passwords"] = passwords
        statements = statements or None
    invoices = None
    if "settings.yaml" in raw:
        settings = raw["settings.yaml"]
        section = dict(settings["invoices"] if "invoices" in settings else settings)
        section.pop("ollama", None)
        section |= {key: shared[key] for key in ("graph_client_id", "graph_authority") if key in shared}
        invoices = {"invoices": section}
        if "ollama" in config:
            invoices["ollama"] = dict(config["ollama"])
    return {
        "monthly_close": monthly, "statements": statements,
        "credit_ledgers": raw.get("credit_ledgers.json"), "invoices": invoices,
    }


def _views(config: dict, secrets: dict) -> dict:
    """What each feature reads from a configuration; equal views mean equal settings."""
    return {
        "monthly_close": runtime_view(config) if "monthly_close" in config else None,
        "statements": statements_view(config, secrets),
        "credit_ledgers": ledgers_view(config),
        "invoices": invoices_view(config),
    }


def render(header: str, sections: dict) -> str:
    """YAML with a header and a comment above each section; values keep their order."""
    parts = [header]
    for name, value in sections.items():
        note = SECTION_NOTES.get(name)
        parts.append(("\n# " + note + "\n") if note else "\n")
        parts.append(yaml.safe_dump(
            {name: value}, allow_unicode=True, sort_keys=False, default_flow_style=False, width=4096,
        ))
    return "".join(parts)


def apply_migration(plan: MigrationPlan, folder: Path | None = None) -> list[Path]:
    """Write, read back and compare the new files; then put them in place and delete the former ones.

    Returns the former files deleted. Anything that does not match stops before the
    former files are touched, and the files written so far are removed.
    """
    targets = [(config_path(folder), render(CONFIG_HEADER, plan.config))]
    if plan.secrets:
        targets.append((secrets_path(folder), render(SECRETS_HEADER, plan.secrets)))
    drafts = []
    try:
        for target, text in targets:
            target.parent.mkdir(parents=True, exist_ok=True)  # only settings.yaml may have existed
            draft = target.with_name(target.name + ".nuevo")
            draft.write_text(text, encoding="utf-8")
            drafts.append((draft, target))
        config = load_config_file(drafts[0][0])
        secrets = read_yaml(drafts[1][0]) if plan.secrets else {}
        if config != plan.config or secrets != plan.secrets or _views(config, secrets) != plan.expected:
            raise ValueError("Los archivos nuevos no dan los mismos valores que los anteriores; no se cambió nada.")
        for draft, target in drafts:
            os.replace(draft, target)
    finally:
        for draft, _ in drafts:
            draft.unlink(missing_ok=True)
    for source in plan.sources:
        source.unlink()
    return plan.sources


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Pasa la configuración anterior a configuracion.yaml y secretos.yaml.")
    parser.add_argument("--apply", action="store_true", help="Escribe los archivos nuevos y borra los anteriores.")
    args = parser.parse_args(argv)
    try:
        plan = plan_migration()
        print(f"Migración de la configuración ({'se aplica' if args.apply else 'vista previa, sin cambios'}):")
        for line in plan.moves:
            print(f"- {line}")
        if not args.apply:
            print("Vista previa: no se cambió nada. Para migrar, repite con -Apply.")
            return 0
        deleted = apply_migration(plan)
    except (ValueError, OSError) as exc:
        print(f"Detenido: {exc}", file=sys.stderr)
        return 1
    print(f"Creado {config_path()}" + (f" y {secrets_path()}" if plan.secrets else "") + ".")
    print("Valores verificados; borrados: " + ", ".join(path.name for path in deleted) + ".")
    print(f"Migrado el {datetime.now().astimezone().isoformat(timespec='seconds')}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
