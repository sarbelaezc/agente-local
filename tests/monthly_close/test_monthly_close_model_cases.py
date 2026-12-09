import json
from dataclasses import replace

import pytest

from monthly_close.evaluation import run_case, score
from monthly_close.model_cases import (
    OUTCOMES, SYNTHETIC_DIR, CaseError, Expected, case_preferences, load_cases, write_case,
)
from shared.local_model import CONTEXT_TOKENS


def test_synthetic_cases_load_with_the_shared_context():
    cases = load_cases(SYNTHETIC_DIR)
    assert len(cases) >= 2 and all(c.origin == "synthetic" and c.confirmed for c in cases)
    assert all(case_preferences(c).approved_senders == [c.mail.sender] for c in cases)
    assert all(c.mail.sender.endswith("@example.test") for c in cases)


def test_a_case_round_trips_and_is_never_overwritten(tmp_path):
    case = load_cases(SYNTHETIC_DIR)[0]
    assert write_case(tmp_path, case) is True
    assert write_case(tmp_path, replace(case, note="otra")) is False
    assert load_cases(tmp_path) == [case]


def _case(**changes) -> str:
    raw = {
        "id": "x", "origin": "real", "confirmed": False, "note": "", "owner": "",
        "mail": {"sender": "a@example.test", "subject": "s", "received": "r", "body": "CUERPO"},
        "context": {}, "expected": {"outcome": "events", "events": []},
    }
    raw.update(changes)
    return json.dumps(raw)


@pytest.mark.parametrize("broken", [
    _case(id=7),
    _case(origin="otro"),
    _case(extra="x"),
    _case(mail={"sender": "a@example.test", "subject": "s", "body": "CUERPO"}),
    _case(expected={"outcome": "events", "events": {}}),
    _case(expected={"outcome": "queued", "field": 3, "events": []}),
    _case(expected={"outcome": "events", "events": ["CUERPO"]}),
    _case(expected={"outcome": "events", "events": [{"merchant": "CUERPO"}]}),
    _case(expected={"outcome": "events", "events": [{
        "merchant": "M", "amount_minor": "1", "currency": "COP", "day": "d", "kind": "purchase",
        "category": "c", "account": "a"}]}),
    _case(expected={"outcome": "events", "events": [{
        "merchant": "M", "amount_minor": 1, "currency": "COP", "day": "d", "kind": "purchase",
        "category": "c", "account": "a", "id": 5}]}),
    _case(context=[]),
    _case(context={"own_accounts": "7788"}),
    _case(context={"own_accounts": [7788]}),
    _case(context={"known_credits": ["x"]}),
    _case(context={"card_accounts": {"4321": 1}}),
])
def test_every_malformed_field_names_the_file(tmp_path, broken):
    (tmp_path / "roto.json").write_text(broken, encoding="utf-8")
    with pytest.raises(CaseError, match="roto.json") as error:
        load_cases(tmp_path)
    assert "CUERPO" not in str(error.value)


def test_a_shared_context_that_is_not_an_object_is_refused(tmp_path):
    (tmp_path / "_context.json").write_text("[]", encoding="utf-8")
    with pytest.raises(CaseError, match="_context.json"):
        load_cases(tmp_path)


def test_a_case_overrides_the_shared_context_key_by_key(tmp_path):
    (tmp_path / "_context.json").write_text(json.dumps({
        "preferences": {"currency": "COP", "timezone": "America/Bogota"}, "own_accounts": ["1111"],
    }), encoding="utf-8")
    (tmp_path / "caso.json").write_text(
        _case(context={"preferences": {"currency": "USD"}, "own_accounts": ["2222"]}), encoding="utf-8",
    )
    context = load_cases(tmp_path)[0].context
    assert context.preferences == {"currency": "USD", "timezone": "America/Bogota"}
    assert context.own_accounts == ["2222"]


@pytest.mark.parametrize("broken", [
    "{no json CUERPO",
    '{"id": "x", "body": "CUERPO"}',
    _case(confirmed="si"),
    _case(expected={"outcome": "otro", "events": []}),
    _case(expected={"outcome": "queued", "events": []}),
])
def test_a_broken_case_names_its_file_without_the_body(tmp_path, broken):
    (tmp_path / "roto.json").write_text(broken, encoding="utf-8")
    with pytest.raises(CaseError, match="roto.json") as error:
        load_cases(tmp_path)
    assert "CUERPO" not in str(error.value)


def test_a_missing_folder_has_no_cases(tmp_path):
    assert load_cases(tmp_path / "no-existe") == []


class RefusingModel:
    def complete_json(self, system, user):
        raise AssertionError("Un caso de lector fijo no debe llamar al modelo.")

    def suggest_categories(self, merchants, categories, examples=None):
        return {"suggestions": []}  # the category step is separate from the extraction


class EmptyModel:
    def complete_json(self, system, user):
        return {"events": []}


def _synthetic() -> dict:
    return {case.id: case for case in load_cases(SYNTHETIC_DIR)}


def test_fixed_reader_cases_match_without_the_model():
    fixed = [case for case in _synthetic().values() if case.note.startswith("Lector fijo:")]
    assert len(fixed) >= 4
    for case in fixed:
        run = run_case(case, RefusingModel())
        assert run.model_calls <= 1  # only the category step may ask the model
        assert score(case, run).passed, case.id


def test_the_other_cases_reach_the_model():
    for case in _synthetic().values():
        if not case.note.startswith("Lector fijo:"):
            assert run_case(case, EmptyModel()).model_calls >= 1, case.id


def test_synthetic_cases_cover_every_outcome():
    cases = _synthetic()
    assert {case.expected.outcome for case in cases.values()} == set(OUTCOMES)
    kinds = {event["kind"] for case in cases.values() for event in case.expected.events}
    assert {"purchase", "pse", "transfer", "own_transfer", "investment", "loan", "income"} <= kinds
    # The prompt asks for no movement at all for these notices, so they cover their kinds with [].
    no_movement = ("compra-rechazada", "promocion", "codigo-verificacion", "pago-tarjeta-otra-redaccion", "aviso-sin-monto")
    for name in no_movement:
        assert cases[name].expected == Expected("events", None, []), name


def test_the_too_long_notice_is_cleaned_whole_but_exceeds_the_window():
    body = _synthetic()["aviso-demasiado-largo"].mail.body
    # Over 40000 characters the notice would stop as an error before reaching the model;
    # at about four characters per token it needs more than CONTEXT_TOKENS * 4 to overflow.
    assert CONTEXT_TOKENS * 4 < len(body) <= 40000
