from __future__ import annotations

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
