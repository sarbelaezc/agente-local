"""Runs the extraction over evaluation cases and scores the model's answers against the expected ones."""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Callable

from monthly_close.extraction import EvidenceError, extract
from monthly_close.model_cases import EVENT_FIELDS, Case, case_preferences
from monthly_close.rule_suggestions import CategoryHistory, propose_purchase_categories
from monthly_close.store import SPECIAL_CATEGORIES
from shared.local_model import JsonModel, LocalModelError
from shared.prompts import load_prompt

PROMPT_FILES = ("category_suggestion.md", "extraction.md", "extraction_correction.md")

GROUP_LABELS = {
    "synthetic": "Sintéticos",
    "real-confirmed": "Reales confirmados",
    "real-unconfirmed": "Reales sin confirmar",
}

CASE_SET_LABELS = {"sinteticos": "sintéticos", "reales": "reales", "todos": "todos"}


class RecordingModel:
    """Wraps a model and counts how many times the extraction asked it."""

    def __init__(self, model: JsonModel) -> None:
        self._model = model
        self.calls = 0

    def complete_json(self, system: str, user: str) -> dict:
        self.calls += 1
        return self._model.complete_json(system, user)

    def suggest_categories(self, merchants: list[str], categories: list[str], examples: list[dict] | None = None) -> dict:
        self.calls += 1
        return self._model.suggest_categories(merchants, categories, examples)


@dataclass(frozen=True)
class CaseRun:
    outcome: str
    field: str | None
    events: list[dict]
    model_calls: int


@dataclass(frozen=True)
class CaseScore:
    case_id: str
    group: str
    used_model: bool
    passed: bool
    fields: dict[str, bool]
    mismatches: list[str]


@dataclass(frozen=True)
class Report:
    case_set: str
    model: str
    prompt_hash: str
    scores: list[CaseScore]
    seconds: float


def with_panel_categories(case: Case, categories: dict[str, str]) -> Case:
    """Replace each expected category by the one the panel stores for that movement, when it exists.

    A category a decision sets (an investment withdrawal, a cash withdrawal) is not one the
    extraction can propose, so the captured category stays.
    """
    decided = set(SPECIAL_CATEGORIES.values())
    events = [
        {**event, "category": category if (category := categories.get(event.get("id"))) and category not in decided
         else event["category"]}
        for event in case.expected.events
    ]
    return replace(case, expected=replace(case.expected, events=events))


def run_case(case: Case, model: JsonModel, history: CategoryHistory | None = None) -> CaseRun:
    """Extract one case and categorize its purchases; a local model failure stops the whole evaluation."""
    recorder = RecordingModel(model)
    context = case.context
    try:
        preferences = case_preferences(case)
        events = extract(
            case.mail, preferences, recorder, own_accounts=context.own_accounts,
            known_credits=context.known_credits, card_accounts=context.card_accounts,
            other_cards=frozenset(context.other_cards), own_cards=frozenset(context.own_cards),
        )
    except EvidenceError as exc:
        return CaseRun("queued", exc.field, [], recorder.calls)
    except ValueError:
        return CaseRun("error", None, [], recorder.calls)
    _, failed = propose_purchase_categories(
        history or CategoryHistory.empty(preferences.categories), preferences.categories, recorder, events,
    )
    if failed:
        raise LocalModelError("Ollama no respondio al sugerir categorias; evaluacion detenida.")
    reduced = [{name: event.get(name) for name in EVENT_FIELDS} for event in events]
    return CaseRun("events", None, reduced, recorder.calls)


def _pair(expected: list[dict], obtained: list[dict]) -> tuple[list[tuple[dict, dict]], int]:
    """Pair events by (amount, currency), then the leftovers by order; also count the unpaired expected ones."""
    remaining = list(obtained)
    partners: list[dict | None] = []
    for event in expected:
        key = (event["amount_minor"], event["currency"])
        match = next((c for c in remaining if (c["amount_minor"], c["currency"]) == key), None)
        if match is not None:
            remaining.remove(match)
        partners.append(match)
    for index, partner in enumerate(partners):
        if partner is None and remaining:
            partners[index] = remaining.pop(0)
    pairs = [(want, got) for want, got in zip(expected, partners) if got is not None]
    return pairs, len(expected) - len(pairs)


def _group(case: Case) -> str:
    if case.origin == "synthetic":
        return "synthetic"
    return "real-confirmed" if case.confirmed else "real-unconfirmed"


def score(case: Case, run: CaseRun) -> CaseScore:
    """Compare a run with the case's expected result; mismatches never quote the notice."""
    expected = case.expected
    mismatches: list[str] = []
    fields = {"outcome": run.outcome == expected.outcome}
    if not fields["outcome"]:
        mismatches.append(f"outcome: esperado {expected.outcome}, obtenido {run.outcome}")
    elif expected.outcome == "queued" and run.field != expected.field:
        fields["outcome"] = False
        mismatches.append(f"campo en revisión: esperado {expected.field}, obtenido {run.field}")
    fields["count"] = len(run.events) == len(expected.events)
    if not fields["count"]:
        mismatches.append(f"count: esperado {len(expected.events)}, obtenido {len(run.events)}")
    pairs, unpaired = _pair(expected.events, run.events)
    for name in EVENT_FIELDS:
        fields[name] = not unpaired and all(want[name] == got[name] for want, got in pairs)
        mismatches.extend(
            f"{name}: esperado {want[name]}, obtenido {got[name]}" for want, got in pairs if want[name] != got[name]
        )
    return CaseScore(
        case.id, _group(case), run.model_calls > 0,
        all(fields.values()), fields, mismatches,
    )


def prompt_version() -> str:
    """Short hash of every monthly close prompt, so a change to any of them changes the version."""
    digest = hashlib.sha256()
    for name in PROMPT_FILES:
        digest.update(load_prompt("monthly_close", name).encode("utf-8"))
    return digest.hexdigest()[:12]


def evaluate(
    cases: list[Case], model: JsonModel, case_set: str, model_name: str,
    history_for: Callable[[Case], CategoryHistory | None] = lambda case: None,
) -> Report:
    started = time.monotonic()
    scores = [score(case, run_case(case, model, history_for(case))) for case in cases]
    prompt_hash = prompt_version()
    return Report(case_set, model_name, prompt_hash, scores, round(time.monotonic() - started, 1))


def accuracy(scores: list[CaseScore]) -> dict[str, float]:
    """Share of correct cases per field, counting only the cases that went through the model."""
    used = [item for item in scores if item.used_model]
    if not used:
        return {}
    return {name: sum(item.fields[name] for item in used) / len(used) for name in used[0].fields}


def save_report(directory: Path, report: Report, now: datetime) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{now:%Y%m%d-%H%M%S}-{report.case_set}.json"
    data = asdict(report)
    data["accuracy"] = {
        group: accuracy([item for item in report.scores if item.group == group])
        for group in GROUP_LABELS if any(item.group == group for item in report.scores)
    }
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
        if isinstance(data, dict):  # the file name already names the case set
            return data
    return None


def _group_lines(group: str, scores: list[CaseScore]) -> list[str]:
    model_scores = [item for item in scores if item.used_model]
    fixed = [item for item in scores if not item.used_model]
    lines = [f"{GROUP_LABELS[group]}: {len(scores)} casos, {sum(item.passed for item in scores)} aprobados"]
    rates = accuracy(scores)
    if rates:
        lines.append("  Acierto por campo (casos con modelo: %d): " % len(model_scores)
                     + ", ".join(f"{name} {round(rate * 100)}%" for name, rate in rates.items()))
    if fixed:
        lines.append(f"  Lector fijo (aparte): {len(fixed)} casos, {sum(item.passed for item in fixed)} aprobados")
    for item in scores:
        if not item.passed:
            lines.append(f"  Falla {item.case_id}:")
            lines.extend(f"    {line}" for line in item.mismatches)
    return lines


def _comparison(report: Report, previous: dict) -> list[str]:
    before = {item["case_id"]: item["passed"] for item in previous.get("scores", [])}
    lines = [
        "Comparación con la corrida anterior:",
        f"  Anterior: modelo {previous.get('model')}, prompt {previous.get('prompt_hash')}",
        f"  Actual: modelo {report.model}, prompt {report.prompt_hash}",
    ]
    changes = [
        f"  {item.case_id}: {'pasó a aprobar' if item.passed else 'pasó a fallar'}"
        for item in report.scores if item.case_id in before and before[item.case_id] != item.passed
    ]
    return lines + (changes or ["  Sin cambios en los casos."])


def format_report(report: Report, previous: dict | None) -> str:
    label = CASE_SET_LABELS.get(report.case_set, report.case_set)
    lines = [f"Evaluación del conjunto {label} con {report.model} (prompt {report.prompt_hash}, {report.seconds} s)"]
    for group in GROUP_LABELS:
        scores = [item for item in report.scores if item.group == group]
        if scores:
            lines.extend(_group_lines(group, scores))
    if previous is not None:
        lines.extend(_comparison(report, previous))
    return "\n".join(lines)
