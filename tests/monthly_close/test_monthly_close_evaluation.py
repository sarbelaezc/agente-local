import json
from dataclasses import replace
from datetime import datetime

import pytest

from monthly_close.evaluation import (
    CaseRun, RecordingModel, accuracy, evaluate, format_report, previous_report, run_case, save_report, score,
)
from monthly_close.model_cases import SYNTHETIC_DIR, Expected, case_preferences, load_cases
from monthly_close.rule_suggestions import CategoryHistory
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

    def suggest_categories(self, merchants, categories, examples=None):
        return {"suggestions": []}


class ExplodingModel:
    def complete_json(self, system, user):
        raise LocalModelError("Ollama no responde")


def test_a_correct_answer_scores_every_field():
    run = run_case(PURCHASE, FakeModel())
    result = score(PURCHASE, run)
    assert run.outcome == "events" and run.model_calls == 2  # extraction + category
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
    assert "Sin cambios en los casos." in format_report(good, previous)
    assert "conjunto sintéticos" in text and "Sin cambios" not in text
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["accuracy"]["synthetic"]["category"] == 1.0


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


def test_a_category_set_by_a_decision_is_not_taken_from_the_panel():
    from monthly_close.evaluation import with_panel_categories

    case = replace(PURCHASE, expected=Expected("events", None, [{**PURCHASE.expected.events[0], "id": "fund"}]))
    result = with_panel_categories(case, {"fund": "Retiros de inversión"})
    assert result.expected.events[0]["category"] == PURCHASE.expected.events[0]["category"]


def test_a_confirmed_case_keeps_its_own_category(tmp_path, monkeypatch):
    from builders import movement

    from monthly_close import main as app
    from monthly_close.store import Store

    Store(tmp_path / "close.sqlite3").import_message("m-real-1", [movement("titular1:real-1", category="Hogar")])
    for confirmed in (False, True):
        _write_real_case(tmp_path, confirmed)
        seen = []
        monkeypatch.setattr(app, "evaluate", lambda cases, *args, **kwargs: seen.extend(cases) or evaluate(cases, *args, **kwargs))
        _run_main(monkeypatch, tmp_path, "evaluate-model", "--cases", "real")
        [case] = seen
        assert case.expected.events[0]["category"] == ("Mercado" if confirmed else "Hogar")


def _run_main(monkeypatch, tmp_path, *argv):
    from monthly_close import main as app

    monkeypatch.setattr(app, "OllamaJsonModel", lambda *args: FakeModel())
    monkeypatch.setattr(app, "require_model", lambda settings: None)
    monkeypatch.setattr(app, "runtime", lambda: {"ollama_url": "http://127.0.0.1:11434", "ollama_model": "test"})
    monkeypatch.setattr("sys.argv", ["monthly_close", *argv, "--data-dir", str(tmp_path)])
    app.main()


def _write_real_case(tmp_path, confirmed=False, preferences=None):
    import json

    from monthly_close.model_cases import SYNTHETIC_DIR, real_dir

    data = json.loads((SYNTHETIC_DIR / "compra-tarjeta.json").read_text(encoding="utf-8"))
    data.update(id="real-1", origin="real", confirmed=confirmed)
    data["expected"]["events"][0]["id"] = "titular1:real-1"
    if preferences is not None:
        data.setdefault("context", {})["preferences"] = preferences
    folder = real_dir(tmp_path)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "real-1.json").write_text(json.dumps(data), encoding="utf-8")


def test_evaluate_model_reports_and_saves_without_touching_the_close(tmp_path, monkeypatch, capsys):
    from builders import movement

    from monthly_close.model_cases import results_dir
    from monthly_close.store import Store

    store = Store(tmp_path / "close.sqlite3")
    store.import_message("m-real-1", [movement("titular1:real-1", category="Hogar")])
    _write_real_case(tmp_path)
    database = tmp_path / "close.sqlite3"
    before = database.read_bytes()
    _run_main(monkeypatch, tmp_path, "evaluate-model", "--cases", "all")
    out = capsys.readouterr().out
    assert database.read_bytes() == before
    assert len(list(results_dir(tmp_path).glob("*-todos.json"))) == 1
    assert "Sintéticos" in out and "Reales sin confirmar" in out


def test_attaching_a_missing_database_never_creates_it(tmp_path):
    from monthly_close.store import Store

    with pytest.raises(FileNotFoundError):
        Store.attach(tmp_path / "close.sqlite3")
    assert not (tmp_path / "close.sqlite3").exists()
    Store(tmp_path / "close.sqlite3")
    assert Store.attach(tmp_path / "close.sqlite3").categories_of([]) == {}


def test_an_unreadable_saved_report_is_skipped(tmp_path):
    good = evaluate([PURCHASE], FakeModel(), "sinteticos", "m1")
    save_report(tmp_path, good, datetime(2026, 12, 8, 10, 0, 0))
    (tmp_path / "20261208-120000-sinteticos.json").write_text("{roto", encoding="utf-8")
    (tmp_path / "20261208-110000-sinteticos.json").write_text("[1]", encoding="utf-8")
    assert previous_report(tmp_path, "sinteticos")["model"] == "m1"


def test_evaluate_model_without_any_case_stops(tmp_path, monkeypatch, capsys):
    with pytest.raises(SystemExit) as stop:
        _run_main(monkeypatch, tmp_path, "evaluate-model", "--cases", "real")
    assert stop.value.code == 1
    assert "No hay casos para evaluar" in capsys.readouterr().err


def test_evaluate_model_without_real_cases_reports_only_synthetic(tmp_path, monkeypatch, capsys):
    _run_main(monkeypatch, tmp_path, "evaluate-model")
    out = capsys.readouterr().out
    assert "Sintéticos" in out and "Reales" not in out
    assert not (tmp_path / "close.sqlite3").exists()


@pytest.mark.parametrize("command", ["scan", "summary"])
def test_cases_option_is_refused_with_other_commands(command, monkeypatch):
    monkeypatch.setattr("sys.argv", ["monthly_close", command, "--cases", "real"])
    from monthly_close import main as app

    with pytest.raises(SystemExit) as stop:
        app.main()
    assert stop.value.code == 2


def test_evaluate_model_loads_the_household_before_reading_the_mailboxes(tmp_path, monkeypatch, capsys):
    from monthly_close import main as app
    from monthly_close.domain import OWNERS, PRIMARY_OWNER, configure_owners
    from tests.local_config import write_close_settings

    write_close_settings(
        {
            "ollama_url": "http://127.0.0.1:11434", "ollama_model": "local-test",
            "graph_client_id": "11111111-2222-3333-4444-555555555555", "max_messages": 50,
            "folder_scan_verified": True,
        },
        owners=[{"name": "Ana"}, {"name": "Luis"}],
        mailboxes=[
            {"name": "casa", "provider": "graph", "owner": "titular1"},
            {"name": "personal", "provider": "gmail", "owner": "titular2", "verified": True},
        ],
    )
    configure_owners({PRIMARY_OWNER: "Ana"})  # what a fresh process has before open_store
    monkeypatch.setattr(app, "OllamaJsonModel", lambda *args: FakeModel())
    monkeypatch.setattr(app, "require_model", lambda settings: None)
    monkeypatch.setattr("sys.argv", ["monthly_close", "evaluate-model", "--cases", "synthetic", "--data-dir", str(tmp_path)])
    app.main()
    assert "Sintéticos" in capsys.readouterr().out
    assert set(OWNERS) == {"titular1", "titular2"}


class CountingModel(FakeModel):
    def __init__(self, **updates) -> None:
        super().__init__(**updates)
        self.suggested = 0

    def suggest_categories(self, merchants, categories, examples=None):
        self.suggested += 1
        return {"suggestions": []}


class SuggestionFailsModel(FakeModel):
    def suggest_categories(self, merchants, categories, examples=None):
        raise LocalModelError("Ollama no responde")


def _history_with_rule(category):
    categories = case_preferences(PURCHASE).categories
    rule = {"pattern": "PANADERIA", "category": category, "decision": "personal"}
    return CategoryHistory([], [rule], categories)


def test_a_rule_in_the_history_sets_the_category_without_asking_the_model():
    category = next(item for item in case_preferences(PURCHASE).categories if item != "Mercado")
    model = CountingModel()
    run = run_case(PURCHASE, model, _history_with_rule(category))
    assert run.events[0]["category"] == category
    assert model.suggested == 0 and run.model_calls == 1
    assert not score(PURCHASE, run).passed


def test_without_history_the_category_comes_from_the_model_step():
    model = CountingModel()
    run = run_case(PURCHASE, model)
    assert run.events[0]["category"] == "Mercado" and model.suggested == 1
    assert run.model_calls == 2 and score(PURCHASE, run).used_model


def test_a_failure_suggesting_categories_stops_the_evaluation():
    with pytest.raises(LocalModelError):
        run_case(PURCHASE, SuggestionFailsModel())


def test_evaluate_gives_each_case_its_own_history():
    category = next(item for item in case_preferences(PURCHASE).categories if item != "Mercado")
    history = _history_with_rule(category)
    seen = []
    report = evaluate(
        [PURCHASE], FakeModel(), "sinteticos", "m",
        history_for=lambda case: seen.append(case.id) or history,
    )
    assert seen == ["compra-tarjeta"]
    assert report.scores[0].mismatches == [f"category: esperado Mercado, obtenido {category}"]


def test_a_real_case_does_not_use_its_own_decision(tmp_path, monkeypatch):
    from builders import movement

    from monthly_close import main as app
    from monthly_close.store import Store

    store = Store(tmp_path / "close.sqlite3")
    store.import_message(
        "real-1", [movement("titular1:real-1", merchant="PANADERIA EL TRIGO", category="Compras", message_id="real-1")],
    )
    store.decide("titular1:real-1", "personal", "Compras")
    _write_real_case(tmp_path, preferences=PURCHASE.context.preferences)
    database = tmp_path / "close.sqlite3"
    before = database.read_bytes()
    seen = []
    monkeypatch.setattr(
        app, "evaluate", lambda cases, *args, **kwargs: seen.append(kwargs["history_for"](cases[0])) or evaluate(cases, *args, **kwargs),
    )
    _run_main(monkeypatch, tmp_path, "evaluate-model", "--cases", "real")
    [history] = seen
    assert history.known("PANADERIA EL TRIGO") is None
    own = CategoryHistory.from_store(Store.attach(database), case_preferences(PURCHASE).categories)
    assert own.known("PANADERIA EL TRIGO") == ("Compras", "history")  # the decision exists; only the exclusion hides it
    assert database.read_bytes() == before


def test_prompt_hash_covers_every_monthly_close_prompt(monkeypatch):
    from monthly_close import evaluation
    from shared import prompts

    class Silent:
        def complete_json(self, system, user):
            return {"events": []}

    def version(changed: str | None = None) -> str:
        real = prompts.load_prompt

        def load(package, name):
            return real(package, name) + ("x" if name == changed else "")

        monkeypatch.setattr(evaluation, "load_prompt", load)
        return evaluation.evaluate([], Silent(), "synthetic", "m").prompt_hash

    base = version()
    for name in ("extraction.md", "extraction_correction.md", "category_suggestion.md"):
        assert version(name) != base
