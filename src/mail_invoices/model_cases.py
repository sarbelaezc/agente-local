"""Evaluation cases for the invoice prompts: one JSON file per case with its expected answer.

A ``fields`` case is the text of an invoice PDF with the fields the person approved in the
workbook; a ``folder`` case is a message as the folder prompt sees it, with the folder the
person filed it in.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

from mail_invoices.assist import FIELDS
from mail_invoices.folders import ConfirmedExample, IncomingMessage
from shared.storage import REPO_ROOT

SYNTHETIC_DIR = REPO_ROOT / "tests" / "mail_invoices" / "model_cases"
ORIGINS = ("synthetic", "real")
MESSAGE_KEYS = ("sender", "subject", "supplier", "body", "invoices")
INVOICE_KEYS = ("supplier", "descriptions", "evidence")


class CaseError(ValueError):
    """An evaluation case file is invalid; the message names the file, never its content."""

    def __init__(self, name: str, reason: str) -> None:
        super().__init__(f"Caso de evaluacion invalido: {name} ({reason}).")


@dataclass(frozen=True)
class FieldCase:
    id: str
    origin: str
    note: str
    text: str
    expected: dict[str, str]  # a subset of FIELDS: issued as AAAA-MM-DD, amount as 1234.56


@dataclass(frozen=True)
class FolderCase:
    id: str
    origin: str
    note: str
    folders: tuple[str, ...]
    message: IncomingMessage
    examples: tuple[ConfirmedExample, ...]
    expected: str | None


Case = FieldCase | FolderCase


def real_dir(data_dir: Path) -> Path:
    return data_dir / "eval" / "real"


def results_dir(data_dir: Path) -> Path:
    return data_dir / "eval" / "resultados"


def _text(value: object, label: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{label} debe ser texto")
    return value


def _check_expected_fields(raw: object) -> dict[str, str]:
    if not isinstance(raw, dict) or not raw or set(raw) - set(FIELDS):
        raise ValueError("expected debe traer uno o mas de number, legal_name, issued, amount, currency")
    expected = {key: _text(value, f"expected.{key}") for key, value in raw.items()}
    try:
        if "issued" in expected:
            date.fromisoformat(expected["issued"])
        if "amount" in expected and not Decimal(expected["amount"]).is_finite():
            raise ValueError
    except (ValueError, InvalidOperation):
        raise ValueError("expected.issued o expected.amount no es valido") from None
    if expected.get("currency", "COP") != "COP":
        raise ValueError("expected.currency solo puede ser COP")
    return expected


def _message(raw: object) -> IncomingMessage:
    if not isinstance(raw, dict) or set(raw) != set(MESSAGE_KEYS):
        raise ValueError("message debe traer sender, subject, supplier, body e invoices")
    invoices = raw["invoices"]
    if not isinstance(invoices, list) or not all(
        isinstance(item, dict) and set(item) == set(INVOICE_KEYS) for item in invoices
    ):
        raise ValueError("message.invoices debe ser una lista de supplier, descriptions y evidence")
    return IncomingMessage(
        *(_text(raw[key], f"message.{key}") for key in MESSAGE_KEYS[:4]),
        tuple({key: _text(item[key], f"invoices.{key}") for key in INVOICE_KEYS} for item in invoices),
    )


def _build(raw: object) -> Case:
    if not isinstance(raw, dict) or not {"id", "kind", "origin", "expected"} <= set(raw):
        raise ValueError("faltan claves obligatorias")
    if raw["origin"] not in ORIGINS:
        raise ValueError("origin invalido")
    case_id, note = _text(raw["id"], "id"), _text(raw.get("note", ""), "note")
    if raw["kind"] == "fields":
        if set(raw) - {"id", "kind", "origin", "note", "text", "expected"}:
            raise ValueError("claves desconocidas")
        return FieldCase(case_id, raw["origin"], note, _text(raw.get("text"), "text"), _check_expected_fields(raw["expected"]))
    if raw["kind"] != "folder":
        raise ValueError("kind debe ser fields o folder")
    if set(raw) - {"id", "kind", "origin", "note", "folders", "message", "examples", "expected"}:
        raise ValueError("claves desconocidas")
    folders = raw.get("folders")
    if not isinstance(folders, list) or not folders or not all(isinstance(item, str) for item in folders):
        raise ValueError("folders debe ser una lista de textos")
    examples = raw.get("examples", [])
    if not isinstance(examples, list) or not all(isinstance(item, dict) and set(item) == {"message", "folder"} for item in examples):
        raise ValueError("examples debe ser una lista de message y folder")
    expected = raw["expected"]
    if not isinstance(expected, dict) or set(expected) != {"folder"}:
        raise ValueError("expected debe traer solo folder")
    folder = expected["folder"]
    if folder is not None and folder not in folders:
        raise ValueError("expected.folder debe ser null o una de folders")
    return FolderCase(
        case_id, raw["origin"], note, tuple(folders), _message(raw.get("message")),
        tuple(ConfirmedExample(_message(item["message"]), _text(item["folder"], "examples.folder")) for item in examples),
        folder,
    )


def load_cases(directory: Path) -> list[Case]:
    """Every case in the folder, in file name order; an invalid file stops the evaluation."""
    if not directory.is_dir():
        return []
    cases = []
    for path in sorted(directory.glob("*.json")):
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise CaseError(path.name, "no es un JSON legible") from error
        try:
            cases.append(_build(raw))
        except ValueError as error:
            raise CaseError(path.name, str(error)) from error
    return cases


def _message_dict(message: IncomingMessage) -> dict:
    return {
        "sender": message.sender, "subject": message.subject, "supplier": message.supplier,
        "body": message.body, "invoices": [dict(item) for item in message.invoices],
    }


def case_to_dict(case: Case) -> dict:
    if isinstance(case, FieldCase):
        return {
            "id": case.id, "kind": "fields", "origin": case.origin, "note": case.note,
            "text": case.text, "expected": case.expected,
        }
    return {
        "id": case.id, "kind": "folder", "origin": case.origin, "note": case.note,
        "folders": list(case.folders), "message": _message_dict(case.message),
        "examples": [{"message": _message_dict(item.message), "folder": item.folder} for item in case.examples],
        "expected": {"folder": case.expected},
    }


def write_case(directory: Path, case: Case) -> bool:
    """Save a case as its own file; an existing file is never overwritten (returns False)."""
    kind = "campos" if isinstance(case, FieldCase) else "carpeta"
    path = directory / f"{kind}-{case.id[:24]}.json"
    directory.mkdir(parents=True, exist_ok=True)
    try:
        with path.open("x", encoding="utf-8") as handle:
            json.dump(case_to_dict(case), handle, ensure_ascii=False, indent=2)
    except FileExistsError:
        return False
    return True
