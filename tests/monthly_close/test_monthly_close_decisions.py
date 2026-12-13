"""What counts: human decisions, investments, withdrawals, USD rates and coverage."""

from __future__ import annotations

import json
import sqlite3

import pytest

from monthly_close.domain import Preferences
from monthly_close.extraction import Mail, extract
from monthly_close.store import SCHEMA, Store
from builders import SENDER, FakeExtractionModel


def own_transfer(preferences) -> list[dict]:
    """A transfer the notice sends to an account registered as the person's own."""
    mail = Mail(
        "own-1", SENDER, "Envio", "2026-03-01T02:15:00Z",
        "Enviaste $ 1.234,56 desde tu cuenta *0001 a la cuenta *7788.",
    )
    model = FakeExtractionModel(merchant="cuenta *7788", kind="own_transfer")
    events = extract(mail, preferences, model, ["7788"])
    assert events[0]["kind"] == "own_transfer"
    return events


def test_step_zero_blocks_missing_or_unconfirmed_answers(preferences):
    raw = preferences.to_dict()
    raw.pop("ask_people")
    with pytest.raises(ValueError):
        Preferences.parse(raw)
    raw = preferences.to_dict()
    raw["confidential_confirmed"] = False
    with pytest.raises(ValueError):
        Preferences.parse(raw)


def test_proposals_never_count_without_human_decision(tmp_path, preferences, mail):
    store = Store(tmp_path / "test.sqlite3")
    with pytest.raises(ValueError, match="paso 0"):
        store.preferences()
    store.configure(preferences.to_dict())
    events = extract(mail, preferences, FakeExtractionModel())
    assert events[0]["day"] == "2026-02-28"
    assert events[0]["amount_minor"] == 123456
    assert events[0]["decision"] is None
    store.import_message(mail.id, events)
    assert "personal 0.00" in store.summary("2026-02")
    store.decide(events[0]["id"], "personal")
    assert "personal 1234.56" in store.summary("2026-02")
    assert store.state()["transactions"][0]["decision"] == "personal"
    assert not hasattr(store, "send")


def test_investment_decision_is_separate_persistent_and_reversible(tmp_path, preferences, mail):
    store = Store(tmp_path / "investment.sqlite3")
    store.configure(preferences.to_dict())
    events = extract(mail, preferences, FakeExtractionModel())
    store.import_message(mail.id, events)
    assert events[0]["decision"] is None
    store.decide(events[0]["id"], "investment", "Compras")
    row = store.state()["transactions"][0]
    assert row["category"] == "Inversiones"
    assert row["decision"] == "investment"
    summary = store.summary("2026-02")
    assert "personal 0.00; familiar 0.00; inversiones 1234.56" in summary
    assert "Dudas abiertas: 0" in summary
    store.import_message(mail.id, events)
    assert store.state()["transactions"][0]["decision"] == "investment"
    with store.connect() as db:
        assert db.execute(
            "SELECT value FROM audit WHERE action='decision-local-user'",
        ).fetchone()[0] == "investment"
    with pytest.raises(ValueError, match="categoría de gasto"):
        store.decide(row["id"], "personal")
    store.decide(row["id"], "personal", "Compras")
    assert "personal 1234.56; familiar 0.00; inversiones 0.00" in store.summary("2026-02")


@pytest.mark.parametrize("decision,category,total", [
    ("investment_withdrawal", "Retiros de inversión", "inversiones -1234.56"),
    ("cash_withdrawal", "Retiro en efectivo", "retiro en efectivo 1234.56"),
])
def test_withdrawals_require_manual_decision_and_apply_correct_expense_totals(
    tmp_path, preferences, mail, decision, category, total,
):
    store = Store(tmp_path / "withdrawal.sqlite3")
    store.configure(preferences.to_dict())
    events = extract(mail, preferences, FakeExtractionModel())
    store.import_message(mail.id, events)
    assert store.state()["transactions"][0]["decision"] is None
    store.decide(events[0]["id"], decision)
    row = store.state()["transactions"][0]
    assert row["category"] == category
    assert row["amount_minor"] == 123456
    summary = store.summary("2026-02")
    expected_personal = "1234.56" if decision == "cash_withdrawal" else "0.00"
    assert f"personal {expected_personal}; familiar 0.00" in summary
    assert total in summary
    store.import_message(mail.id, events)
    assert store.state()["transactions"][0]["decision"] == decision
    with store.connect() as db:
        assert db.execute(
            "SELECT value FROM audit WHERE action='decision-local-user'",
        ).fetchone()[0] == decision
    if decision == "investment_withdrawal":
        with pytest.raises(ValueError, match="categoría de gasto"):
            store.decide(row["id"], "personal")
    else:
        store.decide(row["id"], "personal")
        assert store.state()["transactions"][0]["category"] == "Retiro en efectivo"
    store.decide(row["id"], "personal", "Compras")
    assert store.state()["transactions"][0]["decision"] == "personal"


@pytest.mark.parametrize("decision", ["investment_withdrawal", "cash_withdrawal"])
@pytest.mark.parametrize("kind,account", [
    ("income", "Tarjeta A"), ("loan", "Tarjeta A"), ("card_payment", "Tarjeta A"),
    ("transfer", "Cuenta B"),
])
def test_withdrawals_cannot_override_non_expenses_or_excluded_accounts(
    tmp_path, preferences, mail, decision, kind, account,
):
    store = Store(tmp_path / "withdrawal-guards.sqlite3")
    store.configure(preferences.to_dict())
    events = extract(
        received(mail) if kind == "income" else mail, preferences,
        FakeExtractionModel(kind=kind, account=account),
    )
    # A card payment read from the bank's fixed sentence keeps its kind, without the model's doubt.
    store.import_message(mail.id, [{**events[0], "kind": kind, "note": None}])
    with pytest.raises(ValueError):
        store.decide(events[0]["id"], decision)


def test_cash_expense_category_works_without_configuration_change(tmp_path, preferences, mail):
    store = Store(tmp_path / "cash-category.sqlite3")
    store.configure(preferences.to_dict())
    events = extract(mail, preferences, FakeExtractionModel())
    store.import_message(mail.id, events)
    store.decide(events[0]["id"], "personal", "Retiro en efectivo")
    assert "personal 1234.56" in store.summary("2026-02")
    assert "retiro en efectivo 1234.56" in store.summary("2026-02")
    store.decide(events[0]["id"], "family", "Retiro en efectivo")
    assert "personal 0.00; familiar 1234.56" in store.summary("2026-02")


def test_cash_withdrawal_cannot_turn_own_transfer_into_personal_expense(tmp_path, preferences):
    store = Store(tmp_path / "cash-own-transfer.sqlite3")
    store.configure(preferences.to_dict())
    events = own_transfer(preferences)
    store.import_message("own-1", events)
    with pytest.raises(ValueError, match="Transferencias propias"):
        store.decide(events[0]["id"], "cash_withdrawal")


def test_detected_investment_requires_human_choice_and_cannot_be_consumption(
    tmp_path, preferences, mail,
):
    events = extract(mail, preferences, FakeExtractionModel(kind="investment"))
    assert events[0]["decision"] is None
    store = Store(tmp_path / "investment-kind.sqlite3")
    store.configure(preferences.to_dict())
    store.import_message(mail.id, events)
    for decision in ("personal", "family"):
        with pytest.raises(ValueError, match="inversión"):
            store.decide(events[0]["id"], decision)
    store.decide(events[0]["id"], "investment")
    assert store.state()["transactions"][0]["category"] == "Inversiones"
    store.decide(events[0]["id"], "exclude")
    assert "inversiones 0.00" in store.summary("2026-02")


@pytest.mark.parametrize("kind,account", [("income", "Tarjeta A"), ("transfer", "Cuenta B")])
def test_income_and_excluded_accounts_cannot_become_own_investments(
    tmp_path, preferences, mail, kind, account,
):
    store = Store(tmp_path / "investment-restrictions.sqlite3")
    store.configure(preferences.to_dict())
    events = extract(
        received(mail) if kind == "income" else mail, preferences,
        FakeExtractionModel(kind=kind, account=account),
    )
    store.import_message(mail.id, events)
    with pytest.raises(ValueError):
        store.decide(events[0]["id"], "investment")


def test_repeat_import_and_config_changes_preserve_human_choice(tmp_path, preferences, mail):
    store = Store(tmp_path / "test.sqlite3")
    store.configure(preferences.to_dict())
    events = extract(mail, preferences, FakeExtractionModel())
    store.import_message(mail.id, events)
    store.decide(events[0]["id"], "family")
    changed = preferences.to_dict()
    changed["ask_people"] = False
    store.configure(changed)
    store.import_message(mail.id, events)
    reopened = Store(store.path)
    assert len(reopened.state()["transactions"]) == 1
    assert reopened.state()["transactions"][0]["decision"] == "family"
    assert "familiar 1234.56" in reopened.summary("2026-02")
    with reopened.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM audit WHERE action='decision-local-user'").fetchone()[0] == 1
        assert db.execute("SELECT value FROM audit WHERE action='import'").fetchone()[0] == "1"


def received(mail: Mail) -> Mail:
    """The same notice, worded as money received."""
    return Mail(
        mail.id, mail.sender, mail.subject, mail.received,
        "Recibiste un pago de Tienda en Tarjeta A por $ 1.234,56.",
    )


def test_income_is_extracted_pending_and_counts_only_as_income(tmp_path, preferences, mail):
    store = Store(tmp_path / "income.sqlite3")
    store.configure(preferences.to_dict())
    events = extract(received(mail), preferences, FakeExtractionModel(kind="income", category="Compras"))
    store.import_message(mail.id, events)
    # The person decides; an expense category from the model is never kept for income.
    assert (events[0]["decision"], events[0]["category"]) == (None, "Otros ingresos")
    with pytest.raises(ValueError, match="no es un gasto"):
        store.decide(events[0]["id"], "personal")
    store.decide(events[0]["id"], "income", "Nómina")
    row = store.state()["transactions"][0]
    assert (row["decision"], row["category"]) == ("income", "Nómina")
    summary = store.summary("2026-02")
    assert "personal 0.00; familiar 0.00" in summary
    assert "ingresos 1234.56; balance 1234.56" in summary
    store.decide(events[0]["id"], "exclude", "Nómina")
    assert "ingresos 0.00" in store.summary("2026-02")


def test_a_purchase_cannot_be_counted_as_income(tmp_path, preferences, mail):
    store = Store(tmp_path / "purchase.sqlite3")
    store.configure(preferences.to_dict())
    events = extract(mail, preferences, FakeExtractionModel())
    store.import_message(mail.id, events)
    with pytest.raises(ValueError, match="no puede contarse como ingreso"):
        store.decide(events[0]["id"], "income")


@pytest.mark.parametrize("kind", ["card_payment", "rejected", "promotion", "verification"])
def test_non_expenses_cannot_be_counted(tmp_path, preferences, mail, kind):
    store = Store(tmp_path / "test.sqlite3")
    events = extract(mail, preferences, FakeExtractionModel())
    store.import_message(mail.id, [{**events[0], "kind": kind, "decision": "exclude"}])
    with pytest.raises(ValueError, match="no cuentan"):
        store.decide(events[0]["id"], "personal")
    assert "personal 0.00" in store.summary("2026-02")


def test_manual_usd_rate_preserves_source_and_corrects_legacy_currency(tmp_path, preferences, mail):
    store = Store(tmp_path / "rates.sqlite3")
    store.configure(preferences.to_dict())
    event = extract(mail, preferences, FakeExtractionModel())[0]
    event["amount_minor"] = 1234
    store.import_message(mail.id, [event])
    store.decide(event["id"], "personal", currency="USD", exchange_rate="4200,50")
    row = Store(store.path).state()["transactions"][0]
    assert (row["currency"], row["amount_minor"]) == ("USD", 1234)
    assert row["exchange_rate"] == "4200.50"
    assert row["cop_amount_minor"] == 5183417
    assert "COP: personal 51834.17" in store.summary("2026-02")
    assert "USD:" not in store.summary("2026-02")
    store.decide(event["id"], "family", exchange_rate="4201")
    assert "familiar 51840.34" in store.summary("2026-02")
    store.import_message(mail.id, [event])
    assert len(store.state()["transactions"]) == 1
    with store.connect() as db:
        audit = db.execute(
            "SELECT value FROM audit WHERE action='exchange-local-user' ORDER BY id",
        ).fetchall()
    assert json.loads(audit[0]["value"])["previous_currency"] == "COP"
    assert json.loads(audit[1]["value"])["previous_exchange_rate"] == "4200.50"
    store.decide(event["id"], "exclude")
    assert store.state()["transactions"][0]["decision"] == "exclude"
    store.decide(event["id"], "personal", currency="COP", exchange_rate="")
    assert store.state()["transactions"][0]["cop_amount_minor"] is None


@pytest.mark.parametrize("rate", ["", "0", "-1", "NaN", "Infinity", "1e3", "4.200,50", "1.1234567", "999999999"])
def test_invalid_or_missing_usd_rate_does_not_save_decision(tmp_path, preferences, mail, rate):
    store = Store(tmp_path / "invalid-rate.sqlite3")
    store.configure(preferences.to_dict())
    event = extract(mail, preferences, FakeExtractionModel())[0]
    store.import_message(mail.id, [event])
    before = store.state()
    with pytest.raises(ValueError):
        store.decide(event["id"], "personal", currency="USD", exchange_rate=rate)
    assert store.state() == before


def test_usd_rate_rounding_and_exclusion_without_conversion(tmp_path, preferences, mail):
    store = Store(tmp_path / "rounding.sqlite3")
    store.configure(preferences.to_dict())
    event = extract(mail, preferences, FakeExtractionModel())[0]
    event.update(currency="USD", amount_minor=1)
    store.import_message(mail.id, [event])
    store.decide(event["id"], "exclude", exchange_rate="")
    assert store.state()["transactions"][0]["cop_amount_minor"] is None
    store.decide(event["id"], "personal", exchange_rate="1.5")
    assert store.state()["transactions"][0]["cop_amount_minor"] == 2


def test_usd_conversion_rejects_amount_outside_safe_integer_range(tmp_path, preferences, mail):
    store = Store(tmp_path / "large-rate.sqlite3")
    store.configure(preferences.to_dict())
    event = extract(mail, preferences, FakeExtractionModel())[0]
    event.update(currency="USD", amount_minor=9007199254740991)
    store.import_message(mail.id, [event])
    with pytest.raises(ValueError, match="fuera del rango"):
        store.decide(event["id"], "personal", exchange_rate="2")
    assert store.state()["transactions"][0]["decision"] is None


def test_existing_database_migration_preserves_rows_and_decisions(tmp_path, preferences, mail):
    path = tmp_path / "legacy.sqlite3"
    event = extract(mail, preferences, FakeExtractionModel())[0]
    event["decision"] = "family"
    event.pop("time")  # the legacy table has no hour column
    with sqlite3.connect(path) as db:
        db.executescript(SCHEMA)
        db.execute(
            """INSERT INTO transactions VALUES (
            :id,:message_id,:day,:merchant,:account,:amount_minor,:currency,
            :category,:kind,:decision,:reason)""", event,
        )
    store = Store(path)
    with store.connect() as db:
        row = dict(db.execute("SELECT * FROM transactions").fetchone())
    assert all(row[key] == value for key, value in event.items())
    assert row["exchange_rate"] is None
    assert row["cop_amount_minor"] is None


def test_coverage_never_claims_completeness_automatically(tmp_path):
    store = Store(tmp_path / "test.sqlite3")
    store.coverage("2026-02", "partial", "Faltan avisos.")
    store.coverage("2026-02", "reviewed", "Comparado manualmente.")
    store.coverage("2026-02", "partial", "Nuevo escaneo.")
    assert store.state()["coverage"][0]["note"] == "Comparado manualmente."


def test_a_month_of_the_year_zero_is_not_a_month(tmp_path):
    store = Store(tmp_path / "close.sqlite3")
    with pytest.raises(ValueError):
        store.coverage("0000-01", "reviewed", "x")


def test_new_events_invalidate_reconciled_coverage(tmp_path, preferences, mail):
    store = Store(tmp_path / "test.sqlite3")
    store.coverage("2026-02", "reviewed", "Comparado manualmente.")
    store.import_message(mail.id, extract(mail, preferences, FakeExtractionModel()))
    assert store.state()["coverage"][0]["status"] == "partial"


def test_own_transfers_and_excluded_accounts_are_not_personal(tmp_path, preferences):
    store = Store(tmp_path / "test.sqlite3")
    store.configure(preferences.to_dict())
    events = own_transfer(preferences)
    store.import_message("own-1", events)
    with pytest.raises(ValueError, match="Transferencias propias"):
        store.decide(events[0]["id"], "personal")
    store.decide(events[0]["id"], "family", "Otros gastos")
    assert store.state()["transactions"][0]["category"] == "Otros gastos"
    with pytest.raises(ValueError, match="Categoría"):
        store.decide(events[0]["id"], "family", "Inventada")


def test_excluded_account_cannot_count_as_personal(tmp_path, preferences, mail):
    store = Store(tmp_path / "test.sqlite3")
    store.configure(preferences.to_dict())
    events = extract(mail, preferences, FakeExtractionModel(account="Cuenta B"))
    store.import_message(mail.id, events)
    with pytest.raises(ValueError, match="excluidas"):
        store.decide(events[0]["id"], "personal")


# ---------------------------------------------------------------- step-zero and amount validation


@pytest.mark.parametrize("change,error", [
    ({"location": 5}, "Se esperaba texto"),
    ({"accounts": "Tarjeta A"}, "lista de hasta 100"),
    ({"accounts": ["x"] * 101}, "lista de hasta 100"),
    ({"accounts": []}, "Completa cuentas"),
    ({"currency": "C0P"}, "codigo de tres letras"),
    ({"approved_senders": ["banco.example"]}, "sin comodines"),
    ({"approved_senders": ["*@banco.example"]}, "sin comodines"),
])
def test_invalid_step_zero_answers_are_refused(preferences, change, error):
    with pytest.raises(ValueError, match=error):
        Preferences.parse({**preferences.to_dict(), **change})


def test_an_amount_with_the_decimal_separator_also_in_the_thousands_is_ambiguous():
    from monthly_close.domain import amount_minor

    with pytest.raises(ValueError, match="ambiguo"):
        amount_minor("$1.234.56")


@pytest.mark.parametrize("savings,kind,reason", [
    (True, "purchase", "Confirmar si se paga con ahorros."),
    (False, "transfer", "Confirmar transferencia a una persona."),
])
def test_the_reason_asks_what_step_zero_said_to_ask(preferences, savings, kind, reason):
    from monthly_close.domain import decision_reason

    assert decision_reason(kind, "Tarjeta A", savings, preferences) == reason


# ---------------------------------------------------------------- every refusal of the store


@pytest.fixture
def decided_store(make_store):
    from builders import movement

    store = make_store()
    store.import_message("m1", [movement("a", "TIENDA LUNA"), movement("b", "TIENDA SOL", currency="USD")])
    return store


@pytest.mark.parametrize("call,error", [
    (lambda s: s.scan_checkpoint("scan", "item", "otro"), "reanudación inválido"),
    (lambda s: s.delete_rule(999), "Regla inexistente"),
    (lambda s: s.decide("a", "inventada"), "Decisión no reconocida"),
    (lambda s: s.decide("a", "personal", exchange_rate="4000"), "solo aplica a movimientos USD"),
    (lambda s: s.decide("a", "personal", currency="EUR"), "corregir COP/USD"),
    (lambda s: s.decide_group("titular1", "com:nadie", "personal"), "sin movimientos por decidir"),
    (lambda s: s.mark_between_owners("titular1", "com:TIENDA LUNA", "si"), "entre titulares inválida"),
    (lambda s: s.mark_between_owners("titular1", "com:nadie", True), "Destino sin movimientos"),
    (lambda s: s.delete_group_rule("titular1", "com:nadie"), "Regla de destino inexistente"),
    (lambda s: s.coverage("2026-13", "reviewed", "nota"), "Mes inválido"),
    (lambda s: s.coverage("2026-10", "cerrado", "nota"), "Estado de cobertura inválido"),
])
def test_invalid_store_changes_are_refused_and_change_nothing(decided_store, call, error):
    before = decided_store.state()["transactions"]
    with pytest.raises(ValueError, match=error):
        call(decided_store)
    assert decided_store.state()["transactions"] == before


def test_a_destination_mark_can_apply_without_being_remembered(decided_store):
    assert decided_store.mark_between_owners("titular1", "com:TIENDA LUNA", True) == 1
    with decided_store.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM group_rules").fetchone()[0] == 0


def test_category_suggestions_for_unknown_movements_are_skipped(decided_store):
    saved = decided_store.save_category_suggestions(
        {"a": {"category": "Compras", "source": "rule"}, "nadie": {"category": "Compras", "source": "rule"}},
        replace=False,
    )
    assert saved == 1


def test_a_register_payment_must_enter_pending(decided_store):
    event = {"id": "ledger:x", "decision": "personal"}
    with pytest.raises(ValueError, match="solo entra pendiente"):
        decided_store.import_credit_ledger("titular1", "4444", [event], "CREDITO", None)


def test_a_backup_copy_is_never_overwritten_and_a_locked_old_copy_is_kept(decided_store, monkeypatch):
    from pathlib import Path

    from monthly_close import store as module

    class Frozen(module.datetime):
        @classmethod
        def now(cls, tz=None):
            return module.datetime(2026, 11, 1, 12, 0, 0, tzinfo=tz)

    monkeypatch.setattr(module, "datetime", Frozen)
    target = decided_store.path.with_name(f"{decided_store.path.name}.backup-20261101T120000000000Z")
    target.write_bytes(b"copia anterior")
    with decided_store.connect() as db, pytest.raises(ValueError, match="Ya existe una copia"):
        decided_store._backup(db)
    assert target.read_bytes() == b"copia anterior"

    for day in range(1, 6):
        decided_store.path.with_name(f"{decided_store.path.name}.backup-2026010{day}T000000000000Z").write_bytes(b"x")
    original = Path.unlink

    def unlink(self, *args, **kwargs):
        if self.name.endswith("20260101T000000000000Z"):
            raise PermissionError("abierta")
        return original(self, *args, **kwargs)
    monkeypatch.setattr(Path, "unlink", unlink)
    decided_store._prune_backups()
    assert decided_store.path.with_name(f"{decided_store.path.name}.backup-20260101T000000000000Z").exists()


def test_marking_similar_purchases_keeps_their_notes_and_never_decides(make_store):
    from builders import movement

    store = make_store()
    store.import_message("m", [movement("line", "TIENDA", note="Nota propia"), movement("twin", "TIENDA")])
    store.decide("twin", "personal", "Compras")
    with store.connect() as db:
        store._flag_twin(db, "falta", "twin")  # nothing to mark
        store._flag_twin(db, "line", "twin")
    rows = {row["id"]: row for row in store.state()["transactions"]}
    assert (rows["line"]["decision"], rows["twin"]["decision"]) == (None, "personal")
    assert rows["line"]["note"].startswith("Posible duplicado") and rows["line"]["note"].endswith(" · Nota propia")


def test_what_the_model_read_as_no_expense_waits_for_a_person_who_can_decide_anything(make_store):
    from builders import movement
    from monthly_close.domain import MODEL_DOUBT_NOTE

    store = make_store()
    store.import_message("m0", [movement("rule", "TIENDA")])
    store.decide_group("titular1", "com:TIENDA", "personal", remember=True, category="Compras")
    # The remembered decision for this destination does not decide the doubtful ones.
    store.import_message("m", [
        movement(name, "TIENDA", kind="unknown", decision=None, note=MODEL_DOUBT_NOTE) for name in ("a", "b", "c")
    ])
    store.decide("a", "personal", "Compras")
    store.decide("b", "third_party_payment")
    rows = {row["id"]: row["decision"] for row in store.state()["transactions"]}
    assert rows == {"rule": "personal", "a": "personal", "b": "third_party_payment", "c": None}


def test_a_decision_by_destination_takes_only_the_movements_the_panel_showed(make_store):
    from builders import movement

    store = make_store()
    store.import_message("m", [movement(name, "TIENDA", decision=None) for name in ("a", "b")])
    store.import_message("later", [movement("c", "TIENDA", decision=None)])  # after the page was loaded
    assert store.decide_group("titular1", "com:TIENDA", "personal", ids=["a", "b"]) == 2
    rows = {row["id"]: row["decision"] for row in store.state()["transactions"]}
    assert rows == {"a": "personal", "b": "personal", "c": None}
    with pytest.raises(ValueError, match="cambiaron"):  # "a" is no longer pending
        store.decide_group("titular1", "com:TIENDA", "family", ids=["a", "c"])
    assert {row["id"]: row["decision"] for row in store.state()["transactions"]}["c"] is None


def test_merchants_already_ruled_or_too_short_are_not_asked_about(make_store):
    from builders import movement

    store = make_store()
    store.add_rule("UBER", "Compras", "personal")
    store.import_message("m", [movement("a", "AB"), movement("b", "UBER VIAJE", decision=None, kind="purchase")])
    assert store.unruled_merchants(10) == []


def test_an_invesbot_report_without_its_contribution_comparison_stores_nothing(make_store):
    from monthly_close import invesbot

    store = make_store()
    check = {"product": invesbot.INVESBOT_PRODUCT, "identity": "plan:2026-07"}
    outcome = invesbot.Outcome(differences={}, restore=[], justified_by={})
    with pytest.raises(ValueError, match="Falta la comparación"):
        store.apply_invesbot([check], outcome)
    assert store.state()["statement_checks"] == []


def test_checks_of_other_products_are_stored_without_a_contribution_comparison(make_store):
    from datetime import date

    from monthly_close import invesbot
    from monthly_close import statements as st

    store = make_store()
    credit = st.Statement("CREDITO", "4444", date(2026, 1, 1), date(2026, 1, 31), balance_minor=100)
    store.apply_invesbot(st.Reconciliation([credit], [], []).checks(), invesbot.Outcome(restore=[], differences={}))
    assert [row["product"] for row in store.state()["statement_checks"]] == ["CREDITO"]
