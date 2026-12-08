"""Household members declared in configuracion.yaml and the one-time change of their keys."""
from __future__ import annotations

import sqlite3
from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest

from builders import file_imported, movement
from monthly_close import credit_ledger, invesbot
from monthly_close.domain import parse_owners
from monthly_close.statements import Statement
from monthly_close.store import Store

PREVIOUS = {"titular1": "alfa", "titular2": "beta"}


def test_without_owners_the_household_has_one_generic_member():
    household = parse_owners(None)
    assert household.owners == {"titular1": "Titular 1"} and household.previous_keys == {}


def test_keys_follow_the_order_of_the_list_and_keep_previous_keys():
    household = parse_owners([
        {"name": "Ana", "previous_key": "alfa"}, {"name": "Luz"}, {"name": "Teo", "previous_key": "gama"},
    ])
    assert household.owners == {"titular1": "Ana", "titular2": "Luz", "titular3": "Teo"}
    assert household.previous_keys == {"titular1": "alfa", "titular3": "gama"}


@pytest.mark.parametrize("raw,message", [
    ([], "1 a 20"),
    ([{"name": f"Persona {n}"} for n in range(21)], "1 a 20"),
    ("Ana", "1 a 20"),
    ([{"name": "Ana", "email": "ana@example.test"}], "admite solo"),
    ([{"previous_key": "alfa"}], "admite solo"),
    ([{"name": ""}], "vacio"),
    ([{"name": "Ana"}, {"name": "Ana"}], "mismo nombre"),
    ([{"name": "Ana", "previous_key": "Alfa"}], "previous_key"),
    ([{"name": "Ana", "previous_key": "hogar"}], "previous_key"),
    ([{"name": "Ana", "previous_key": "alfa"}, {"name": "Luz", "previous_key": "alfa"}], "misma previous_key"),
    ([{"name": "Ana"}, {"name": "Luz", "previous_key": "titular1"}], "otro titular"),
])
def test_invalid_owner_lists_stop(raw, message):
    with pytest.raises(ValueError, match=message):
        parse_owners(raw)


def old_database(path: Path) -> None:
    """A database whose rows still carry the members' previous keys."""
    store = Store(path)
    with store.connect() as db:
        db.execute("INSERT INTO owner_accounts VALUES ('0008','beta')")
        db.execute("INSERT INTO group_rules (owner, group_key, decision) VALUES ('alfa','com:TIENDA','family')")
        db.execute(
            """INSERT INTO statement_checks (identity,owner,product,suffix,period_start,period_end,
            movements,matched,missing,checked_at) VALUES ('CTA_AHORROS:0001:2026-01-31:beta','beta',
            'CTA_AHORROS','0001','2026-01-01','2026-01-31',0,0,0,'t')""",
        )
    file_imported(store, [movement("x", message_id="beta-import:x", owner="beta")])


def owners_by_table(store: Store) -> dict[str, list[str]]:
    with store.connect() as db:
        return {
            table: sorted({row["owner"] for row in db.execute(f"SELECT owner FROM {table}")})
            for table in ("transactions", "group_rules", "owner_accounts", "statement_checks")
        }


def test_previous_keys_are_renamed_once_after_a_backup(tmp_path):
    path = tmp_path / "close.sqlite3"
    old_database(path)

    store = Store(path, PREVIOUS)

    assert owners_by_table(store) == {
        "transactions": ["titular2"], "group_rules": ["titular1"],
        "owner_accounts": ["titular2"], "statement_checks": ["titular2"],
    }
    assert store.identity_keys() == PREVIOUS
    with store.connect() as db:
        assert db.execute("SELECT count(*) FROM audit WHERE action='migrate-owner-key'").fetchone()[0] == 2
    assert len(list(tmp_path.glob("close.sqlite3.backup-*"))) == 1
    # Opening again, with or without the previous keys, changes nothing more.
    Store(path, PREVIOUS)
    assert Store(path).identity_keys() == PREVIOUS
    assert len(list(tmp_path.glob("close.sqlite3.backup-*"))) == 1


def test_identifiers_keep_the_previous_key_so_nothing_is_imported_twice(tmp_path):
    path = tmp_path / "close.sqlite3"
    old_database(path)
    store = Store(path, PREVIOUS)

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


def test_rows_of_an_undeclared_member_stop_the_close(tmp_path):
    path = tmp_path / "close.sqlite3"
    old_database(path)
    with pytest.raises(ValueError, match="no declara"):
        Store(path)


def test_a_previous_key_that_contradicts_the_migration_done_stops(tmp_path):
    path = tmp_path / "close.sqlite3"
    old_database(path)
    Store(path, PREVIOUS)
    with pytest.raises(ValueError, match="no coincide"):
        Store(path, {"titular1": "beta", "titular2": "alfa"})


def test_rows_with_both_keys_stop_without_migrating(tmp_path):
    path = tmp_path / "close.sqlite3"
    old_database(path)
    with sqlite3.connect(path) as db:
        db.execute("INSERT INTO owner_accounts VALUES ('0009','titular2')")
    with pytest.raises(ValueError, match="clave anterior y con titular2"):
        Store(path, PREVIOUS)
    assert not list(tmp_path.glob("close.sqlite3.backup-*"))
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT count(*) FROM owner_accounts WHERE owner='beta'").fetchone()[0] == 1


def test_a_previous_key_equal_to_the_current_one_changes_nothing(tmp_path):
    path = tmp_path / "close.sqlite3"
    file_imported(Store(path), [movement("x", owner="titular1")])
    before = owners_by_table(Store(path))
    Store(path, {"titular1": "titular1"})
    assert owners_by_table(Store(path)) == before == {
        "transactions": ["titular1"], "group_rules": [], "owner_accounts": [], "statement_checks": [],
    }
