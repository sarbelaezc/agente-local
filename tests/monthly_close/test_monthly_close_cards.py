from __future__ import annotations

from datetime import date

from builders import statement_line

from monthly_close.store import Store


def purchase(store: Store, ident: str, **extra) -> None:
    store.import_message(f"m-{ident}", [{
        "id": ident, "message_id": f"m-{ident}", "day": "2026-10-05", "merchant": "TIENDA FICTICIA",
        "account": "Tarjeta A", "amount_minor": 1000, "currency": "COP", "category": "Compras",
        "kind": "purchase", "decision": "personal", "reason": "sintetico", **extra,
    }])


def card_of(store: Store, ident: str) -> tuple[str | None, str | None]:
    row = next(row for row in store.state()["transactions"] if row["id"] == ident)
    return row["card_product"], row["card_suffix"]


def audited(store: Store, action: str) -> list[str]:
    with store.connect() as db:
        return [row["value"] for row in db.execute("SELECT value FROM audit WHERE action=?", (action,))]


def test_a_notice_card_suffix_is_stored(make_store):
    store = make_store()
    purchase(store, "a", card_suffix="1234")
    assert card_of(store, "a") == (None, "1234")


def test_a_statement_fills_the_card_of_a_movement_without_one(make_store):
    store = make_store()
    purchase(store, "a")
    store.record_statements([], [], cards=[("a", "TARJETA_VISA", "0002")])
    assert card_of(store, "a") == ("TARJETA_VISA", "0002")
    assert audited(store, "card-from-statement") == ["TARJETA_VISA:*0002"]


def test_a_statement_never_replaces_the_number_from_the_notice(make_store):
    store = make_store()
    purchase(store, "a", card_suffix="1234")
    store.record_statements([], [], cards=[("a", "TARJETA_VISA", "0002")])
    assert card_of(store, "a") == (None, "1234")
    assert audited(store, "card-from-statement") == []


def test_a_statement_adds_the_brand_to_the_same_number(make_store):
    store = make_store()
    purchase(store, "a", card_suffix="0002")
    store.record_statements([], [], cards=[("a", "TARJETA_VISA", "0002")])
    assert card_of(store, "a") == ("TARJETA_VISA", "0002")
    assert audited(store, "card-from-statement") == ["TARJETA_VISA:*0002"]


def test_a_statement_never_labels_a_savings_account_movement(make_store):
    store = make_store()
    purchase(store, "a", account="Cuenta de ahorros")
    store.record_statements([], [], cards=[("a", "TARJETA_VISA", "0002")])
    assert card_of(store, "a") == (None, None)
    assert audited(store, "card-from-statement") == []


def test_a_statement_never_labels_an_excluded_account_movement(make_store):
    store = make_store(excluded_accounts=["Cuenta B"])
    purchase(store, "a", account="Cuenta B", decision="exclude")
    store.record_statements([], [], cards=[("a", "TARJETA_VISA", "0002")])
    assert card_of(store, "a") == (None, None)
    assert audited(store, "card-from-statement") == []


def test_a_statement_never_labels_an_income(make_store):
    store = make_store()
    purchase(store, "a", kind="income", decision="income", category="Otros ingresos")
    store.record_statements([], [], cards=[("a", "TARJETA_VISA", "0002")])
    assert card_of(store, "a") == (None, None)
    assert audited(store, "card-from-statement") == []


def test_a_statement_labels_a_purchase_of_an_unknown_account(make_store):
    store = make_store()
    purchase(store, "a", account="Desconocida")
    store.record_statements([], [], cards=[("a", "TARJETA_VISA", "0002")])
    assert card_of(store, "a") == ("TARJETA_VISA", "0002")
    assert audited(store, "card-from-statement") == ["TARJETA_VISA:*0002"]


def test_statement_events_keep_their_card(make_store):
    store = make_store()
    store.record_statements([], [statement_line("x", "TIENDA", card_product="TARJETA_VISA", card_suffix="0002")])
    assert card_of(store, "stmt:x") == ("TARJETA_VISA", "0002")


def test_cards_change_no_decision_or_amount(make_store):
    store = make_store()
    purchase(store, "a")
    before = next(row for row in store.state()["transactions"] if row["id"] == "a")
    store.record_statements([], [], cards=[("a", "TARJETA_VISA", "0002")])
    after = next(row for row in store.state()["transactions"] if row["id"] == "a")
    for field in ("decision", "amount_minor", "category"):
        assert after[field] == before[field]


def check(product: str, start: str, end: str, suffix: str, owner: str = "titular1") -> dict:
    return {
        "identity": f"{product}|{suffix}|{start}", "owner": owner, "product": product, "suffix": suffix,
        "period_start": start, "period_end": end, "movements": 3, "matched": 3,
        "missing": 0, "balance_minor": None,
    }


def card_key(store: Store, ident: str) -> str | None:
    return next(row for row in store.state()["transactions"] if row["id"] == ident)["card"]


def test_state_names_each_card(make_store):
    store = make_store()
    purchase(store, "a")
    store.record_statements([], [], cards=[("a", "TARJETA_VISA", "0002")])
    assert card_key(store, "a") == "titular1|TARJETA_VISA|0002"
    assert store.state()["cards"] == [
        {"key": "titular1|TARJETA_VISA|0002", "owner": "titular1", "label": "Visa *0002"},
    ]


def test_a_movement_without_a_card_has_none(make_store):
    store = make_store()
    purchase(store, "a")
    assert card_key(store, "a") is None
    assert store.state()["cards"] == []


def test_a_renewed_card_is_one_card(make_store):
    store = make_store()
    store.record_statements([
        check("TARJETA_VISA", "2026-01-01", "2026-01-31", "1111"),
        check("TARJETA_VISA", "2026-03-01", "2026-03-31", "2222"),
    ], [])
    store.update_reconciled_coverage(date(2026, 4, 15))
    store.decide_card_series("titular1", "TARJETA_VISA", "2222", "TARJETA_VISA:1111")
    purchase(store, "old", card_suffix="1111")
    purchase(store, "new", card_suffix="2222")
    assert card_key(store, "old") == card_key(store, "new") == "titular1|TARJETA_VISA|1111"
    assert store.state()["cards"] == [
        {"key": "titular1|TARJETA_VISA|1111", "owner": "titular1", "label": "Visa *1111 / *2222"},
    ]


def test_a_notice_number_takes_the_brand_of_its_statements(make_store):
    store = make_store()
    store.record_statements([check("TARJETA_VISA", "2026-01-01", "2026-01-31", "0002")], [])
    purchase(store, "a", card_suffix="0002")
    assert card_key(store, "a") == "titular1|TARJETA_VISA|0002"


def test_the_same_number_of_two_owners_is_two_cards(make_store):
    store = make_store()
    store.record_statements([
        check("TARJETA_VISA", "2026-01-01", "2026-01-31", "0002"),
        check("TARJETA_MASTERCARD", "2026-01-01", "2026-01-31", "0002", owner="titular2"),
    ], [])
    purchase(store, "a", card_suffix="0002")
    store.import_message("m-b", [{
        "id": "b", "message_id": "m-b", "day": "2026-10-05", "merchant": "TIENDA FICTICIA",
        "account": "Tarjeta A", "amount_minor": 1000, "currency": "COP", "category": "Compras",
        "kind": "purchase", "decision": "personal", "reason": "sintetico", "card_suffix": "0002",
    }], owner="titular2")
    assert card_key(store, "a") == "titular1|TARJETA_VISA|0002"
    assert card_key(store, "b") == "titular2|TARJETA_MASTERCARD|0002"
    assert [card["owner"] for card in store.state()["cards"]] == ["titular1", "titular2"]


def test_an_account_named_after_a_card_is_that_card(make_store):
    store = make_store()
    store.record_statements([check("TARJETA_MASTERCARD", "2026-01-01", "2026-01-31", "5419")], [])
    purchase(store, "notice", card_suffix="5419")
    purchase(store, "file", account="TC *5419")
    purchase(store, "unknown", account="TC *7777")
    purchase(store, "savings", account="Ahorros *6562")
    assert card_key(store, "file") == card_key(store, "notice") == "titular1|TARJETA_MASTERCARD|5419"
    assert card_key(store, "unknown") == "titular1||7777"
    assert card_key(store, "savings") is None
    assert card_of(store, "file") == (None, None)  # read from the account; the stored row is untouched


def test_an_unknown_number_is_a_card_of_its_own(make_store):
    store = make_store()
    purchase(store, "a", card_suffix="7777")
    assert card_key(store, "a") == "titular1||7777"
    assert store.state()["cards"] == [
        {"key": "titular1||7777", "owner": "titular1", "label": "Tarjeta *7777"},
    ]
