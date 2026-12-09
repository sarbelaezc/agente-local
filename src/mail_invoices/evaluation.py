"""Score the two invoice prompts against evaluation cases; nothing is read from the mailbox or written to Excel."""
from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from mail_invoices.assist import FIELDS, _plain, ask_fields, grounded
from mail_invoices.folders import ConfirmedExample, IncomingMessage, bounded_context, suggest_folder
from mail_invoices.model_cases import Case, FieldCase, FolderCase
from shared.local_model import JsonModel
from shared.prompts import load_prompt

PROMPTS = ("invoice_fields.md", "folder_suggestion.md")
# ok: the field the person approved; wrong: another value found in the text;
# rejected: a value the text does not contain (the app discards it); missing: no answer.
OUTCOME_TEXT = {"ok": "acierto", "wrong": "otro valor", "rejected": "descartado", "missing": "sin respuesta"}


class RecordingModel:
    """Count the model calls of a case, to tell model answers from confirmed decisions."""

    def __init__(self, model: JsonModel) -> None:
        self._model = model
        self.calls = 0

    def complete_json(self, system: str, user: str) -> dict[str, Any]:
        self.calls += 1
        return self._model.complete_json(system, user)


@dataclass(frozen=True)
class FieldScore:
    case_id: str
    origin: str
    outcomes: dict[str, str]

    @property
    def passed(self) -> bool:
        return all(outcome == "ok" for outcome in self.outcomes.values())


@dataclass(frozen=True)
class FolderScore:
    case_id: str
    origin: str
    used_model: bool
    expected: str | None
    actual: str | None

    @property
    def passed(self) -> bool:
        return self.expected == self.actual


@dataclass(frozen=True)
class Report:
    case_set: str
    model: str
    prompt_hash: str
    fields: list[FieldScore]
    folders: list[FolderScore]
    seconds: float


def prompt_version() -> str:
    joined = "\n".join(load_prompt("mail_invoices", name) for name in PROMPTS)
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()[:12]


def _letters(text: str) -> str:
    return "".join(char for char in _plain(text) if char.isalnum())


def _same(field: str, value: object, expected: str) -> bool:
    if field == "issued":
        return value == date.fromisoformat(expected)
    if field == "amount":
        return value == Decimal(expected)
    if field == "legal_name":
        # «S.A.» and «S.A» are the same supplier: only letters and digits count.
        return _letters(str(value)) == _letters(expected)
    return str(value).upper() == expected.upper()


def score_fields(case: FieldCase, model: JsonModel) -> FieldScore:
    """Ask for every field, then judge each one the way the app does: only values found in the text count."""
    answer = ask_fields(case.text, model)
    outcomes = {}
    for field in FIELDS:
        if field not in case.expected:
            continue
        proposed = answer.get(field) if isinstance(answer, dict) else None
        if proposed in (None, ""):
            outcomes[field] = "missing"
            continue
        value = grounded(field, proposed, case.text)
        outcomes[field] = "rejected" if not value else "ok" if _same(field, value, case.expected[field]) else "wrong"
    return FieldScore(case.id, case.origin, outcomes)


def _identity(message: IncomingMessage) -> tuple[str, str, str]:
    """The same message as the decision store keeps it, without the suppliers the model may have filled."""
    bounded = bounded_context(message)
    return bounded.sender, bounded.subject, bounded.body


def score_folder(case: FolderCase, model: JsonModel, decisions: Sequence[ConfirmedExample] = ()) -> FolderScore:
    """Suggest the folder as a batch does; the person's decision on this same message is left out."""
    examples = (*case.examples, *(item for item in decisions if _identity(item.message) != _identity(case.message)))
    recorder = RecordingModel(model)
    suggestion = suggest_folder(case.message, case.folders, model=recorder, confirmed_examples=examples)
    return FolderScore(case.id, case.origin, recorder.calls > 0, case.expected, suggestion.folder)


def evaluate(
    cases: Sequence[Case], model: JsonModel, case_set: str, model_name: str,
    decisions: Sequence[ConfirmedExample] = (),
) -> Report:
    """Score every case; an Ollama failure stops the whole evaluation."""
    started = time.monotonic()
    fields = [score_fields(case, model) for case in cases if isinstance(case, FieldCase)]
    folders = [
        score_folder(case, model, decisions if case.origin == "real" else ())
        for case in cases if isinstance(case, FolderCase)
    ]
    return Report(case_set, model_name, prompt_version(), fields, folders, round(time.monotonic() - started, 1))


def _percent(part: int, whole: int) -> str:
    return f"{round(100 * part / whole)}%" if whole else "-"


def field_accuracy(scores: Sequence[FieldScore]) -> dict[str, str]:
    accuracy = {}
    for field in FIELDS:
        outcomes = [score.outcomes[field] for score in scores if field in score.outcomes]
        accuracy[field] = _percent(outcomes.count("ok"), len(outcomes))
    return accuracy


def format_report(report: Report, previous: dict | None) -> str:
    """Counts, rates and failing case ids only: never invoice text or values."""
    lines = [f"Evaluación de facturas ({report.case_set}) con {report.model} (prompt {report.prompt_hash}, {report.seconds} s)"]
    if report.fields:
        passed = sum(score.passed for score in report.fields)
        rates = ", ".join(f"{field} {rate}" for field, rate in field_accuracy(report.fields).items())
        lines.append(f"Campos de factura: {len(report.fields)} casos, {passed} aprobados")
        lines.append(f"  Acierto por campo: {rates}")
        for score in report.fields:
            if not score.passed:
                failed = "; ".join(
                    f"{field}: {OUTCOME_TEXT[outcome]}" for field, outcome in score.outcomes.items() if outcome != "ok"
                )
                lines.append(f"  Falla {score.case_id}: {failed}")
    if report.folders:
        with_model = [score for score in report.folders if score.used_model]
        lines.append(
            f"Carpeta sugerida: {len(report.folders)} casos, {sum(s.passed for s in report.folders)} aprobados "
            f"(con modelo: {sum(s.passed for s in with_model)} de {len(with_model)}; "
            f"por tus decisiones: {sum(s.passed for s in report.folders if not s.used_model)} de "
            f"{len(report.folders) - len(with_model)})"
        )
        for score in report.folders:
            if not score.passed:
                lines.append(
                    f"  Falla {score.case_id}: esperado {score.expected or 'ninguna'}, obtenido {score.actual or 'ninguna'}"
                )
    lines.extend(_comparison(report, previous))
    return "\n".join(lines)


def _comparison(report: Report, previous: dict | None) -> list[str]:
    if previous is None:
        return []
    lines = [
        "Comparación con la corrida anterior:",
        f"  Anterior: modelo {previous.get('model')}, prompt {previous.get('prompt_hash')}",
    ]
    before = {
        item.get("case_id"): bool(item.get("passed"))
        for group in ("fields", "folders") for item in previous.get(group, []) if isinstance(item, dict)
    }
    changes = []
    for score in [*report.fields, *report.folders]:
        if score.case_id in before and before[score.case_id] != score.passed:
            changes.append(f"  {score.case_id}: {'pasó a aprobar' if score.passed else 'pasó a fallar'}")
    return lines + (changes or ["  Sin cambios en los casos."])


def save_report(directory: Path, report: Report, now: datetime) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{now:%Y%m%d-%H%M%S}-{report.case_set}.json"
    data = asdict(report)
    for group, scores in (("fields", report.fields), ("folders", report.folders)):
        for item, score in zip(data[group], scores):
            item["passed"] = score.passed
    data["accuracy"] = field_accuracy(report.fields)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def previous_report(directory: Path, case_set: str) -> dict | None:
    """The newest saved report of the same case set, or None when there is none."""
    if not directory.is_dir():
        return None
    for path in sorted(directory.glob(f"*-{case_set}.json"), reverse=True):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict):
            return data
    return None
