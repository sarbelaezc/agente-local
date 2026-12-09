"""Household members declared in configuracion.yaml and the keys stored identifiers keep."""
from __future__ import annotations

from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest

from builders import file_imported, movement
from monthly_close import credit_ledger, invesbot
from monthly_close.domain import parse_owners
from monthly_close.statements import Statement
from monthly_close.store import Store


def test_without_owners_the_household_has_one_generic_member():
    assert parse_owners(None) == {"titular1": "Titular 1"}


def test_keys_follow_the_order_of_the_list():
    owners = parse_owners([{"name": "Ana"}, {"name": "Luz"}, {"name": "Teo"}])
    assert owners == {"titular1": "Ana", "titular2": "Luz", "titular3": "Teo"}


@pytest.mark.parametrize("raw,message", [
    ([], "1 a 20"),
    ([{"name": f"Persona {n}"} for n in range(21)], "1 a 20"),
    ("Ana", "1 a 20"),
    ([{"name": "Ana", "email": "ana@example.test"}], "admite solo el campo name"),
    ([{"name": "Ana", "previous_key": "alfa"}], "admite solo el campo name"),
    ([{"previous_key": "alfa"}], "admite solo el campo name"),
    (["Ana"], "admite solo el campo name"),
    ([{"name": ""}], "vacio"),
    ([{"name": "Ana"}, {"name": "Ana"}], "mismo nombre"),
])
def test_invalid_owner_lists_stop(raw, message):
    with pytest.raises(ValueError, match=message):
        parse_owners(raw)


def old_database(path: Path) -> None:
    """A database whose rows still carry keys that monthly_close.owners does not declare."""
    store = Store(path)
    with store.connect() as db:
        db.execute("INSERT INTO owner_accounts VALUES ('0008','beta')")
    file_imported(store, [movement("x", message_id="beta-import:x", owner="beta")])


def test_rows_of_an_undeclared_member_stop_the_close(tmp_path):
    path = tmp_path / "close.sqlite3"
    old_database(path)
    with pytest.raises(ValueError, match=r"no declara \(beta\)"):
        Store(path)


def test_identifiers_keep_the_identity_key_so_nothing_is_imported_twice(tmp_path):
    store = Store(tmp_path / "close.sqlite3")
    with store.connect() as db:
        db.execute("INSERT INTO owner_identity VALUES ('titular2','beta')")
    file_imported(store, [movement("n1", message_id="beta-import:n1", owner="titular2")])
    assert store.identity_keys() == {"titular2": "beta"}
    assert store.identity_key("titular1") == "titular1"

    # A statement read again has the identity already stored.
    statement = Statement(
        "CTA_AHORROS", "0001", date(2026, 1, 1), date(2026, 1, 31),
        owner="titular2", identity_key=store.identity_key("titular2"),
    )
    assert statement.identity == "CTA_AHORROS:0001:2026-01-31:beta"
    assert replace(statement, owner="titular1").identity == "CTA_AHORROS:0001:2026-01-31"
    # A notice completes the movement brought from the member's files instead of adding one.
    store.import_message("m-n1", [movement("n1")], owner="titular2")
    with store.connect() as db:
        assert [tuple(row) for row in db.execute("SELECT owner, message_id FROM transactions")] == [
            ("titular2", "m-n1"),
        ]
    # Register payments and Invesbot reports keep their ids too.
    config = credit_ledger.LedgerConfig("titular2", "4444", "Consumo", tmp_path / "libro.xlsx", "Hoja", ())
    payment = credit_ledger.Payment(date(2026, 1, 15), 1000, 0, 0, 1000, False)
    [before] = credit_ledger.events(replace(config, owner="beta"), [payment], "Créditos")
    [after] = credit_ledger.events(config, [payment], "Créditos", store.identity_key("titular2"))
    assert after["id"] == before["id"]
    report = invesbot.Report("titular2", "Plan", date(2026, 1, 31), date(2025, 1, 1), 0, 0, 0, 0, 0, 0)
    assert invesbot.report_identity(replace(report, identity_key="beta")).endswith(":beta")
