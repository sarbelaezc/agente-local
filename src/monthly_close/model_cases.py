"""Evaluation cases for the extraction model: one JSON file per notice with its expected result."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from monthly_close.domain import Preferences
from monthly_close.extraction import Mail
from shared.storage import REPO_ROOT

SYNTHETIC_DIR = REPO_ROOT / "tests" / "monthly_close" / "model_cases"
OUTCOMES = ("events", "queued", "error")
EVENT_FIELDS = ("merchant", "amount_minor", "currency", "day", "kind", "category", "account")
ORIGINS = ("synthetic", "real")
CONTEXT_KEYS = ("preferences", "own_accounts", "known_credits", "card_accounts", "other_cards", "own_cards")
CONTEXT_DEFAULTS = {
    "preferences": dict, "own_accounts": list, "known_credits": list,
    "card_accounts": dict, "other_cards": list, "own_cards": list,
}
CASE_KEYS = {"id", "origin", "confirmed", "note", "owner", "mail", "context", "expected"}
MAIL_KEYS = ("sender", "subject", "received", "body")


class CaseError(ValueError):
    """An evaluation case file is invalid; the message names the file, never the notice body."""

    def __init__(self, name: str, reason: str) -> None:
        super().__init__(f"Caso de evaluacion invalido: {name} ({reason}).")


@dataclass(frozen=True)
class CaseContext:
    preferences: dict
    own_accounts: list[str]
    known_credits: list[dict]
    card_accounts: dict[str, str]
    other_cards: list[str]
    own_cards: list[str]


@dataclass(frozen=True)
class Expected:
    outcome: str
    field: str | None
    events: list[dict]


@dataclass(frozen=True)
class Case:
    id: str
    origin: str
    confirmed: bool
    note: str
    owner: str
    mail: Mail
    context: CaseContext
    expected: Expected


def real_dir(data_dir: Path) -> Path:
    return data_dir / "eval" / "real"


def results_dir(data_dir: Path) -> Path:
    return data_dir / "eval" / "resultados"


def _text(value: object, label: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{label} debe ser texto")
    return value


def _check_event(event: object) -> dict:
    if not isinstance(event, dict):
        raise ValueError("cada evento debe ser un objeto")
    if not set(EVENT_FIELDS) <= set(event) <= set(EVENT_FIELDS) | {"id"}:
        raise ValueError("un evento no trae exactamente los campos esperados")
    for name in EVENT_FIELDS:
        if name == "amount_minor":
            if type(event[name]) is not int:
                raise ValueError("amount_minor debe ser entero")
        else:
            _text(event[name], name)
    if "id" in event:
        _text(event["id"], "id")
    return dict(event)


def _check_context(raw: dict) -> CaseContext:
    values = {}
    for key, kind in CONTEXT_DEFAULTS.items():
        value = raw.get(key, kind())
        if not isinstance(value, kind):
            raise ValueError(f"context.{key} tiene un tipo invalido")
        values[key] = value
    for key in ("own_accounts", "other_cards", "own_cards"):
        if not all(isinstance(item, str) for item in values[key]):
            raise ValueError(f"context.{key} debe ser una lista de textos")
    if not all(isinstance(item, dict) for item in values["known_credits"]):
        raise ValueError("context.known_credits debe ser una lista de objetos")
    if not all(isinstance(k, str) and isinstance(v, str) for k, v in values["card_accounts"].items()):
        raise ValueError("context.card_accounts debe mapear texto a texto")
    return CaseContext(**values)


def _merge_context(shared: dict, own: object) -> dict:
    if not isinstance(own, dict):
        raise ValueError("context debe ser un objeto")
    merged = {**shared, **own}
    shared_preferences, own_preferences = shared.get("preferences"), own.get("preferences")
    if isinstance(shared_preferences, dict) and isinstance(own_preferences, dict):
        merged["preferences"] = {**shared_preferences, **own_preferences}
    return merged


def _build_case(raw: object, shared: dict) -> Case:
    if not isinstance(raw, dict) or not {"id", "origin", "confirmed", "mail", "expected"} <= set(raw):
        raise ValueError("faltan claves obligatorias")
    if set(raw) - CASE_KEYS:
        raise ValueError("claves desconocidas")
    if raw["origin"] not in ORIGINS:
        raise ValueError("origin invalido")
    if type(raw["confirmed"]) is not bool:
        raise ValueError("confirmed debe ser booleano")
    mail = raw["mail"]
    if not isinstance(mail, dict) or set(mail) != set(MAIL_KEYS):
        raise ValueError("mail debe traer sender, subject, received y body")
    case_id = _text(raw["id"], "id")
    expected = raw["expected"]
    if not isinstance(expected, dict) or expected.get("outcome") not in OUTCOMES:
        raise ValueError("expected.outcome invalido")
    field = expected.get("field")
    if (expected["outcome"] == "queued") != (field is not None):
        raise ValueError("expected.field va solo con queued y es obligatorio con queued")
    if field is not None:
        _text(field, "expected.field")
    events = expected.get("events", [])
    if not isinstance(events, list):
        raise ValueError("expected.events debe ser una lista")
    context = _check_context(_merge_context(shared, raw.get("context", {})))
    return Case(
        case_id, raw["origin"], raw["confirmed"],
        _text(raw.get("note", ""), "note"), _text(raw.get("owner", ""), "owner"),
        Mail(case_id, *(_text(mail[key], f"mail.{key}") for key in MAIL_KEYS)),
        context,
        Expected(expected["outcome"], field, [_check_event(event) for event in events]),
    )


def _read(path: Path) -> object:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise CaseError(path.name, "no es un JSON legible") from error


def load_cases(directory: Path) -> list[Case]:
    """Load every case in the folder, each inheriting the shared `_context.json` when it exists."""
    if not directory.is_dir():
        return []
    shared_path = directory / "_context.json"
    shared = _read(shared_path) if shared_path.exists() else {}
    if not isinstance(shared, dict):
        raise CaseError(shared_path.name, "debe ser un objeto")
    cases = []
    for path in sorted(directory.glob("*.json")):
        if path.name.startswith("_"):
            continue
        try:
            cases.append(_build_case(_read(path), shared))
        except ValueError as error:
            if isinstance(error, CaseError):
                raise
            raise CaseError(path.name, str(error)) from error
    return cases


def case_preferences(case: Case) -> Preferences:
    return Preferences.parse(case.context.preferences)


def case_to_dict(case: Case) -> dict:
    mail = case.mail
    expected = {"outcome": case.expected.outcome, "events": case.expected.events}
    if case.expected.field is not None:
        expected["field"] = case.expected.field
    context = case.context
    return {
        "id": case.id, "origin": case.origin, "confirmed": case.confirmed,
        "note": case.note, "owner": case.owner,
        "mail": {"sender": mail.sender, "subject": mail.subject, "received": mail.received, "body": mail.body},
        "context": {key: getattr(context, key) for key in CONTEXT_KEYS},
        "expected": expected,
    }


def write_case(directory: Path, case: Case) -> bool:
    """Save a case as its own file; an existing file is never overwritten (returns False)."""
    path = directory / f"{case.id[:24]}.json"
    directory.mkdir(parents=True, exist_ok=True)
    try:
        with path.open("x", encoding="utf-8") as handle:
            json.dump(case_to_dict(case), handle, ensure_ascii=False, indent=2)
    except FileExistsError:
        return False
    return True
