from dataclasses import replace
from datetime import datetime

import pytest

from monthly_close.evaluation import (
    CaseRun, RecordingModel, accuracy, evaluate, format_report, previous_report, run_case, save_report, score,
)
from monthly_close.model_cases import SYNTHETIC_DIR, Expected, load_cases
from shared.local_model import LocalModelError

CASES = {case.id: case for case in load_cases(SYNTHETIC_DIR)}
PURCHASE = CASES["compra-tarjeta"]
FIXED = CASES["pago-tarjeta-fijo"]


class FakeModel:
    def __init__(self, **updates) -> None:
        self.event = {
            "merchant": "PANADERIA EL TRIGO", "account": "Tarjeta A", "amount_text": "$54.900,00",
            "currency": "COP", "date_text": "", "category": "Mercado", "kind": "purchase", "savings": False,
        }
        self.event.update(updates)

    def complete_json(self, system, user):
        return {"events": [self.event]}


class ExplodingModel:
    def complete_json(self, system, user):
        raise LocalModelError("Ollama no responde")


def test_a_correct_answer_scores_every_field():
    run = run_case(PURCHASE, FakeModel())
    result = score(PURCHASE, run)
    assert run.outcome == "events" and run.model_calls == 1
    assert result.passed and result.used_model and result.group == "synthetic"
    assert all(result.fields.values()) and result.mismatches == []


def test_a_wrong_category_fails_only_that_field():
    result = score(PURCHASE, run_case(PURCHASE, FakeModel(category="Compras")))
    assert not result.passed
    assert [name for name, ok in result.fields.items() if not ok] == ["category"]
    assert result.mismatches == ["category: esperado Mercado, obtenido Compras"]


def test_a_fixed_reader_case_does_not_count_for_the_model():
    result = score(FIXED, run_case(FIXED, ExplodingModel()))
    assert result.passed and not result.used_model
    assert accuracy([result]) == {}


def test_a_queued_and_an_error_outcome_are_scored():
    queued = run_case(PURCHASE, FakeModel(amount_text="9999"))
    assert (queued.outcome, queued.field) == ("queued", "amount_text")
    expected_queued = replace(PURCHASE, expected=Expected("queued", "amount_text", []))
    assert score(expected_queued, queued).passed
    assert not score(PURCHASE, queued).passed
    error = run_case(PURCHASE, FakeModel(account="Cuenta X"))
    assert (error.outcome, error.field) == ("error", None)
    assert score(replace(PURCHASE, expected=Expected("error", None, [])), error).passed
    assert not score(expected_queued, error).fields["outcome"]


def test_a_different_event_count_fails_count():
    run = CaseRun("events", None, [], 1)
    result = score(PURCHASE, run)
    assert not result.fields["count"] and not result.passed


def test_an_ollama_failure_stops_the_evaluation():
    with pytest.raises(LocalModelError):
        evaluate([PURCHASE], ExplodingModel(), "sinteticos", "modelo")


def test_recording_model_counts_calls():
    recorder = RecordingModel(FakeModel())
    recorder.complete_json("s", "u")
    assert recorder.calls == 1


def test_accuracy_counts_only_model_cases():
    right = score(PURCHASE, run_case(PURCHASE, FakeModel()))
    wrong = score(PURCHASE, run_case(PURCHASE, FakeModel(category="Compras")))
    fixed = score(FIXED, run_case(FIXED, ExplodingModel()))
    rates = accuracy([right, wrong, fixed])
    assert rates["category"] == 0.5 and rates["merchant"] == 1.0


def test_a_wrong_amount_with_the_same_count_fails():
    run = run_case(PURCHASE, FakeModel())
    wrong = CaseRun("events", None, [{**run.events[0], "amount_minor": 1}], 1)
    result = score(PURCHASE, wrong)
    assert not result.passed and not result.fields["amount_minor"] and result.fields["count"]
    assert "amount_minor: esperado 5490000, obtenido 1" in result.mismatches


def test_reports_compare_only_with_the_same_case_set(tmp_path):
    assert previous_report(tmp_path, "sinteticos") is None
    good = evaluate([PURCHASE], FakeModel(), "sinteticos", "m1")
    bad = evaluate([PURCHASE], FakeModel(category="Compras"), "sinteticos", "m2")
    other = evaluate([PURCHASE], FakeModel(), "reales", "m3")
    save_report(tmp_path, good, datetime(2026, 12, 8, 10, 0, 0))
    path = save_report(tmp_path, other, datetime(2026, 12, 8, 11, 0, 0))
    assert path.name == "20261208-110000-reales.json"
    previous = previous_report(tmp_path, "sinteticos")
    assert previous["model"] == "m1"
    assert "anterior" not in format_report(good, None)
    text = format_report(bad, previous)
    assert "m1" in text and "m2" in text and "compra-tarjeta: pasó a fallar" in text
    assert "compra-tarjeta: pasó a aprobar" in format_report(good, {**previous, "scores": [
        {"case_id": "compra-tarjeta", "passed": False}]})


def test_the_report_never_prints_the_notice_body():
    case = replace(PURCHASE, mail=replace(PURCHASE.mail, body=PURCHASE.mail.body + " CUERPO_PRIVADO"))
    report = evaluate([case], FakeModel(category="Compras"), "sinteticos", "m")
    assert "CUERPO_PRIVADO" not in format_report(report, None)


def test_panel_category_replaces_the_captured_one_when_the_row_exists():
    from monthly_close.evaluation import with_panel_categories

    events = [
        {**PURCHASE.expected.events[0], "id": "present", "category": "Mercado"},
        {**PURCHASE.expected.events[0], "id": "absent", "category": "Mercado"},
    ]
    case = replace(PURCHASE, expected=Expected("events", None, events))
    result = with_panel_categories(case, {"present": "Hogar", "other": "Ocio"})
    assert [event["category"] for event in result.expected.events] == ["Hogar", "Mercado"]
    assert case.expected.events[0]["category"] == "Mercado"
