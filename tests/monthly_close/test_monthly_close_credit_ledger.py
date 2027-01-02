"""A credit's payment register as complementary evidence, with a fictitious workbook."""
from __future__ import annotations

import io
import sys
from contextlib import contextmanager
from dataclasses import replace
from datetime import date, datetime
from hashlib import sha256

import pytest
from openpyxl import Workbook, load_workbook

from monthly_close import credit_ledger
from monthly_close import main as app
from monthly_close import statements as st
from monthly_close.domain import DUPLICATE_NOTE, UNVERIFIED_NOTE, Preferences
from monthly_close.outlook import StatementFile
from monthly_close.store import Store
from shared.config import ledgers_view, load_config
from shared.run_log import run_log
from tests.local_config import update_close, write_secrets

HEADER = ["", "Cuota", "Fecha", "Pago", "Abono Capital", "Pago Capital", "Pago Intereses",
          "Seguros y Cargos Adicionales", "Pago Total"]
# Between the January and February cut-offs the capital drops by 1,000,000.
ROWS = [
    ["", "?", "???", 5000, 5000, 0, 0, 0, 5000],
    ["", 0, datetime(2025, 1, 15), 503047, 0, 294548, 203553, 4946, 10376],  # older typo: ignored
    ["", 1, datetime(2026, 1, 15), 355000, 0, 300000, 50000, 5000, 355000],
    ["", 1, datetime(2026, 1, 20), 500000, 500000, 0, 0, 0, 500000],
    ["", 2, datetime(2026, 1, 30), 245000, 0, 200000, 40000, 5000, 245000],
    ["", 3, datetime(2026, 2, 15), 355000, 0, 0, 0, 0, 0],  # still to be paid
]


def credit_text(cut: str, balance: str, paid: str) -> str:
    return (
        "OBLIGACIÓN Nº: 5550004444\n"
        f"TOTAL {paid} 600,000.00\n"
        f"FECHA CORTE EXTRACTO {cut}\n"
        f"SALDO DE CAPITAL {balance}\n"
    )


def statement_instalments(store: Store) -> int:
    with store.connect() as db:
        return db.execute("SELECT COUNT(*) FROM transactions WHERE message_id LIKE 'statement:CREDITO:%'").fetchone()[0]


@pytest.fixture
def setup(tmp_path, categories):
    def build(rows=ROWS, bonus_months=(6, 12), statement_owner="titular1"):
        folder = tmp_path / f"case{len(list(tmp_path.iterdir()))}"
        folder.mkdir()
        book = Workbook()
        sheet = book.active
        sheet.title = "Hoja1"
        sheet.append(HEADER)
        for row in rows:
            sheet.append(row)
        book.save(folder / "pagos.xlsx")
        update_close(credit_ledgers=[{
            "owner": "titular1", "suffix": "4444", "name": "Carro de prueba", "path": str(folder / "pagos.xlsx"),
            "sheet": "Hoja1", "bonus_months": list(bonus_months), "category": "Transporte", "payroll": True,
        }])
        store = Store(folder / "close.sqlite3")
        preferences = Preferences.parse({
            "location": "Ciudad de prueba", "timezone": "America/Bogota", "currency": "COP",
            "accounts": ["Tarjeta A"], "excluded_accounts": [], "transfer_label": "Familiar",
            "ask_savings": True, "ask_people": True, "approved_senders": ["avisos@example.test"],
            "categories": categories, "confidential_confirmed": True,
        })
        store.configure(preferences.to_dict())
        statements = [
            st.parse("CREDITO", "202601", credit_text("1/05/2026", "9,000,000.00", "245,000.00")),
            st.parse("CREDITO", "202602", credit_text("2/05/2026", "8,000,000.00", "245,000.00")),
        ]
        for statement in statements:
            statement.owner = statement_owner
        report = st.reconcile(statements, [], date(2026, 1, 1))
        store.record_statements(report.checks(), [st.missing_event(c, "Otros gastos", "Otros ingresos") for c in report.missing])
        return folder, store, preferences
    return build


def test_register_is_read_only_when_it_matches_the_bank(setup):
    folder, store, preferences = setup()
    store.import_message("own", [{
        "id": "own", "message_id": "own", "day": "2026-01-20", "merchant": "PAGO DE CREDITO", "account": "Cuenta de ahorros",
        "amount_minor": 50000000, "currency": "COP", "category": "Otros gastos", "kind": "loan", "decision": None,
        "reason": "Revisar.",
    }])
    lines = app.import_credit_ledgers(store, folder, preferences)
    assert "3 pagos leidos" in lines[0].line and "1 posibles duplicados" in lines[0].line
    rows = {r["id"]: r for r in store.state()["transactions"]}
    ledger = sorted((r for r in rows.values() if r["id"].startswith("ledger:")), key=lambda r: r["day"])
    assert [(r["day"], r["amount_minor"], r["decision"], r["category"]) for r in ledger] == [
        ("2026-01-15", 35500000, None, "Transporte"), ("2026-01-20", 50000000, None, "Transporte"),
        ("2026-01-30", 24500000, None, "Transporte"),
    ]
    assert ledger[0]["note"] == "Capital 300.000 · intereses 50.000 · seguros 5.000"
    assert statement_instalments(store) == 0
    assert "registro de pagos" in rows["own"]["note"] and rows["own"]["decision"] is None
    again = app.import_credit_ledgers(store, folder, preferences)
    assert "0 nuevos" in again[0].line


def save_rows(folder, rows) -> None:
    book = Workbook()
    sheet = book.active
    sheet.title = "Hoja1"
    sheet.append(HEADER)
    for row in rows:
        sheet.append(row)
    book.save(folder / "pagos.xlsx")


def ledger_rows(store: Store) -> list[dict]:
    return sorted((r for r in store.state()["transactions"] if r["id"].startswith("ledger:")), key=lambda r: r["day"])


def test_equal_payments_are_kept_apart_by_owner_and_product(setup):
    folder, store, preferences = setup()
    config = credit_ledger.load_configs()[0]
    payments = credit_ledger.read_payments(config, date(2026, 1, 1))[:1]
    configs = [config, replace(config, owner="titular2"), replace(config, product="HIPOTECARIO")]
    for item in configs:
        events = credit_ledger.events(item, payments, "Transporte")
        assert store.import_credit_ledger(item.owner, item.suffix, events, item.product)["imported"] == 1
    rows = ledger_rows(store)
    assert len({r["id"] for r in rows}) == 3
    with store.connect() as db:
        scopes = {
            (r["owner"], r["message_id"].split(":")[1])
            for r in db.execute("SELECT owner,message_id FROM transactions WHERE id LIKE 'ledger:%'")
        }
    assert scopes == {
        ("titular1", "CREDITO"), ("titular2", "CREDITO"), ("titular1", "HIPOTECARIO"),
    }
    for item in configs:
        assert store.import_credit_ledger(
            item.owner, item.suffix, credit_ledger.events(item, payments, "Transporte"), item.product,
        )["imported"] == 0


@pytest.mark.parametrize("note", [None, f"Revisar · {UNVERIFIED_NOTE}"])
def test_a_movement_with_the_value_of_a_register_payment_keeps_its_note_and_no_rule_decides_it(setup, note):
    folder, store, preferences = setup()
    config = credit_ledger.load_configs()[0]
    event = credit_ledger.events(config, credit_ledger.read_payments(config, date(2026, 1, 1))[:1], "Transporte")[0]
    store.import_message("aviso", [{
        "id": "aviso", "message_id": "aviso", "day": event["day"], "merchant": "TIENDA FICTICIA",
        "account": "Tarjeta A", "amount_minor": event["amount_minor"], "currency": "COP", "category": "Compras",
        "kind": "purchase", "decision": None, "reason": "Aviso.", "note": note,
    }])
    assert store.import_credit_ledger(config.owner, config.suffix, [event], config.product)["possible_duplicates"] == 1
    store.add_rule("TIENDA FICTICIA", "Compras", "personal")
    row = next(r for r in store.state()["transactions"] if r["id"] == "aviso")
    assert row["decision"] is None
    assert row["note"].startswith(DUPLICATE_NOTE) and f"*{config.suffix}" in row["note"]
    assert (UNVERIFIED_NOTE in row["note"]) is (note is not None)


def test_a_new_register_payment_takes_a_reviewed_month_back_to_partial(setup):
    folder, store, preferences = setup()
    config = credit_ledger.load_configs()[0]
    event = credit_ledger.events(config, credit_ledger.read_payments(config, date(2026, 1, 1))[:1], "Transporte")[0]
    month = event["day"][:7]
    store.coverage(month, "reviewed", "Revisado a mano.")
    store.import_credit_ledger(config.owner, config.suffix, [event], config.product)
    with store.connect() as db:
        assert db.execute("SELECT status FROM coverage WHERE month=?", (month,)).fetchone()[0] == "partial"


@pytest.mark.parametrize("owner,product", [("titular2", "CREDITO"), ("titular1", "HIPOTECARIO")])
def test_a_matching_legacy_payment_keeps_its_id_and_decision(setup, owner, product):
    folder, store, preferences = setup()
    config = replace(credit_ledger.load_configs()[0], owner=owner, product=product)
    payment = credit_ledger.read_payments(config, date(2026, 1, 1))[0]
    event = credit_ledger.events(config, [payment], "Transporte")[0]
    legacy_identity = f"{config.suffix}|{payment.day.isoformat()}|{payment.total_minor}|{int(payment.extra)}"
    legacy_id = "ledger:" + sha256(legacy_identity.encode()).hexdigest()
    store.import_credit_ledger(owner, config.suffix, [{**event, "id": legacy_id}], product)
    store.decide(legacy_id, "family", "Compras")
    other = replace(config, owner="titular1", product="CREDITO")
    assert store.import_credit_ledger(
        other.owner, other.suffix, credit_ledger.events(other, [payment], "Transporte"), other.product,
    )["imported"] == 1
    result = store.import_credit_ledger(owner, config.suffix, [event], product)
    assert result["imported"] == 0 and result["corrected"] == 0
    kept = next(r for r in ledger_rows(store) if r["id"] == legacy_id)
    assert (kept["owner"], kept["decision"], kept["category"]) == (owner, "family", "Compras")
    assert len(ledger_rows(store)) == 2


def test_a_register_cannot_be_validated_with_another_owners_statements(setup):
    folder, store, preferences = setup(statement_owner="titular2")
    before = store.state()["transactions"]
    with pytest.raises(ValueError, match="Faltan extractos"):
        app.import_credit_ledgers(store, folder, preferences)
    assert store.state()["transactions"] == before


def test_two_saved_ids_for_the_same_payment_stop_without_losing_decisions(setup):
    folder, store, preferences = setup()
    config = credit_ledger.load_configs()[0]
    events = credit_ledger.events(config, credit_ledger.read_payments(config, date(2026, 1, 1)), "Transporte")
    event = events[0]
    store.import_credit_ledger(config.owner, config.suffix, [event])
    with store.connect() as db:
        db.execute(
            """INSERT INTO transactions (id,message_id,day,merchant,account,amount_minor,
            currency,category,kind,decision,reason,group_key,note,owner)
            SELECT ?,message_id,day,merchant,account,amount_minor,currency,category,kind,
            decision,reason,group_key,note,owner FROM transactions WHERE id=?""",
            (event["legacy_id"], event["id"]),
        )
    store.decide(event["id"], "personal", "Transporte")
    store.decide(event["legacy_id"], "family", "Compras")
    before = store.state()["transactions"]
    with store.connect() as db:
        audits = db.execute("SELECT COUNT(*) FROM audit").fetchone()[0]
    with pytest.raises(ValueError, match="dos identificadores"):
        store.import_credit_ledger(config.owner, config.suffix, [events[1], event])
    assert store.state()["transactions"] == before
    with store.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM audit").fetchone()[0] == audits


def test_a_register_matches_its_owners_statements(setup):
    folder, store, preferences = setup(statement_owner="titular2")
    raw = [dict(item) for item in ledgers_view(load_config())]
    raw[0]["owner"] = "titular2"
    update_close(credit_ledgers=raw)
    app.import_credit_ledgers(store, folder, preferences)
    assert len(ledger_rows(store)) == 3
    assert {r["owner"] for r in ledger_rows(store)} == {"titular2"}


def test_a_payment_corrected_in_the_register_replaces_the_old_one_and_keeps_its_decision(setup):
    folder, store, preferences = setup()
    app.import_credit_ledgers(store, folder, preferences)
    store.set_payroll_deduction("titular1", "4444")
    first, extra, last = ledger_rows(store)
    store.decide(first["id"], "family", "Compras")
    store.decide(extra["id"], "exclude")  # the person had marked it «No cuenta»
    store.decide(last["id"], "personal", "Transporte")
    # The date and a few pesos of interest of the first payment are corrected, and the
    # capital payment marked «No cuenta» was in fact paid with the last fortnight.
    rows = [list(row) for row in ROWS]
    rows[2][2], rows[2][6], rows[2][8] = datetime(2026, 1, 16), 50010, 355010
    del rows[3]
    rows[3][5] += 500000  # the bank still sees the same capital in the period
    rows[3][8] += 500000
    save_rows(folder, rows)
    lines = app.import_credit_ledgers(store, folder, preferences)
    assert "2 nuevos, 3 pagos que ya no estan en el registro quitados" in lines[0].line, lines
    after = ledger_rows(store)
    assert [(r["day"], r["amount_minor"], r["decision"], r["category"]) for r in after] == [
        ("2026-01-16", 35501000, "family", "Compras"), ("2026-01-30", 74500000, "personal", "Transporte"),
    ]
    assert after[0]["note"] == "Capital 300.000 · intereses 50.010 · seguros 5.000"
    ids = {r["id"] for r in store.state()["transactions"]}
    assert first["id"] not in ids and extra["id"] not in ids and "payroll:" + first["id"] not in ids
    # The corrected payment mirrors its payroll income again.
    assert "payroll:" + after[0]["id"] in ids
    with store.connect() as db:
        actions = [row[0] for row in db.execute("SELECT action FROM audit ORDER BY id")]
    assert "ledger-row-removed" in actions and "ledger-correction" in actions
    # Importing the same register again changes nothing.
    again = app.import_credit_ledgers(store, folder, preferences)
    assert "0 nuevos, 0 pagos que ya no estan" in again[0].line


def test_a_payment_with_a_new_split_keeps_its_decision_and_shows_the_split(setup):
    folder, store, preferences = setup()
    app.import_credit_ledgers(store, folder, preferences)
    first = ledger_rows(store)[0]
    store.decide(first["id"], "family", "Compras")
    rows = [list(row) for row in ROWS]
    rows[2][6], rows[2][7] = 49000, 6000  # same total: a different split of interest and insurance
    save_rows(folder, rows)
    lines = app.import_credit_ledgers(store, folder, preferences)
    assert "0 nuevos, 0 pagos que ya no estan" in lines[0].line
    row = next(r for r in ledger_rows(store) if r["id"] == first["id"])
    assert (row["decision"], row["category"]) == ("family", "Compras")
    assert row["note"] == "Capital 300.000 · intereses 49.000 · seguros 6.000"


def test_register_that_does_not_match_the_bank_imports_nothing(setup):
    rows = [list(row) for row in ROWS]
    rows[3][4] = rows[3][3] = rows[3][8] = 400000  # a capital payment the bank never saw
    folder, store, preferences = setup(rows)
    with pytest.raises(ValueError, match="no cuadra"):
        app.import_credit_ledgers(store, folder, preferences)
    assert not any(r["id"].startswith("ledger:") for r in store.state()["transactions"])


def test_payroll_income_only_for_fortnights_and_pending_for_bonus_extras(setup):
    for bonus_months, extra_twin in [((6, 12), False), ((1,), True)]:
        folder, store, preferences = setup(bonus_months=bonus_months)
        app.import_credit_ledgers(store, folder, preferences)
        store.set_payroll_deduction("titular1", "4444")
        for row in store.state()["transactions"]:
            if row["id"].startswith("ledger:"):
                store.decide(row["id"], "family")
        rows = store.state()["transactions"]
        fortnights = [r for r in rows if r["id"].startswith("payroll:")]
        assert sorted(r["amount_minor"] for r in fortnights) == [24500000, 35500000]
        assert {r["decision"] for r in fortnights} == {"income"}
        extras = [r for r in rows if r["id"].startswith("payroll-extra:")]
        assert [(r["amount_minor"], r["decision"]) for r in extras] == ([(50000000, None)] if extra_twin else [])


def test_statement_instalments_are_not_imported_again_for_a_credit_with_register(setup, monkeypatch):
    folder, store, preferences = setup()
    app.import_credit_ledgers(store, folder, preferences)
    update_close(statement_senders=["banco@example.test"])
    write_secrets({"titular1": "x"})
    texts = {"Extracto_1_202602_CREDITO_4444.pdf": credit_text("2/05/2026", "8,000,000.00", "245,000.00")}

    class Reader:
        def statement_files(self, *args):
            for name in texts:
                yield StatementFile(name, name.encode(), "2026-03-01T00:00:00+00:00")

    @contextmanager
    def fake_source(*args):
        yield Reader()

    monkeypatch.setattr(app, "open_source", fake_source)
    monkeypatch.setattr(st, "decrypt_text", lambda content, password, layout=False, reading=None, isolated=False: texts[content.decode()])
    result = app.reconcile_statements(store, folder, {}, preferences, date(2026, 1, 1))
    assert result["imported"] == 0
    assert statement_instalments(store) == 0


def test_sheet_with_header_below_and_without_capital_payment_column(tmp_path):
    book = Workbook()
    sheet = book.active
    sheet.title = "Libre Consumo"
    sheet.append([])
    sheet.append(["", "N", "Fecha", "Pago Intereses", "Pago Capital", "Seguros y Cargos Adicionales", "Pago Total", "", "Total Crédito", 21000000])
    sheet.append(["", 1, datetime(2026, 1, 15), 92729, 31021, 2887, 126637])
    sheet.append(["", 2, datetime(2026, 6, 3), 0, 1470000, 0, 1470000])
    sheet.append(["", 3, datetime(2026, 11, 15), 0, 0, 0, 0])
    book.save(tmp_path / "libro.xlsx")
    config = credit_ledger.LedgerConfig("titular1", "4444", "Consumo", tmp_path / "libro.xlsx", "Libre Consumo", (6, 12), payroll=True)
    payments = credit_ledger.read_payments(config, date(2026, 1, 1))
    assert [(p.day.isoformat(), p.capital_minor, p.total_minor, p.extra) for p in payments] == [
        ("2026-01-15", 3102100, 12663700, False), ("2026-06-03", 147000000, 147000000, True),
    ]
    sources = [e["message_id"].rsplit(":", 1)[1] for e in credit_ledger.events(config, payments, "Vivienda")]
    assert sources == ["payroll", "bonus"]


def test_a_damaged_register_stops_with_a_controlled_error(tmp_path):
    (tmp_path / "libro.xlsx").write_bytes(b"not a workbook")
    config = credit_ledger.LedgerConfig("titular1", "4444", "Consumo", tmp_path / "libro.xlsx", "Hoja", (6, 12), payroll=True)
    with pytest.raises(credit_ledger.LedgerError, match="No se pudo abrir"):
        credit_ledger.read_payments(config)


def test_register_settings_are_validated(tmp_path):
    update_close()
    assert credit_ledger.load_configs() == []
    update_close(credit_ledgers=[{"suffix": "12a4"}])
    with pytest.raises(credit_ledger.LedgerError):
        credit_ledger.load_configs()
    update_close(credit_ledgers=[{
        "owner": "Titular uno", "suffix": "4444", "name": "x", "path": "x.xlsx", "sheet": "Hoja1"}])
    with pytest.raises(credit_ledger.LedgerError, match="titular"):
        credit_ledger.load_configs()


def mortgage_text(end: str, paid_day: str, total: str) -> str:
    return (
        "EXTRACTO DE CRÉDITO HIPOTECARIO\n"
        f"{end} {end} $ 1,500,000.00 $ 150,000,000.00\n"
        "NÚMERO DE CRÉDITO\n11122233344\n"
        f"{paid_day} PAGO CUOTA 1,000,000.00 480,000.00 0.00 20,000.00 0.00 0.00 0.00 0.00 {total}\n"
    )


def test_mortgage_register_is_checked_by_payments_and_keeps_its_cents(tmp_path, categories):
    book = Workbook()
    sheet = book.active
    sheet.title = "Pagos Reales"
    sheet.append([])
    sheet.append(["", "N", "Fecha", "Pago Intereses", "Pago Capital", "Seguros y Cargos Adicionales", "Pago Total"])
    sheet.append(["", 1, datetime(2026, 2, 26), 480000.1234567, 1000000.4100001, 20000, 1500000.53])
    book.save(tmp_path / "hipotecario.xlsx")
    update_close(credit_ledgers=[{
        "owner": "titular1", "suffix": "3344", "name": "Hipotecario", "path": str(tmp_path / "hipotecario.xlsx"),
        "sheet": "Pagos Reales", "category": "Vivienda", "product": "HIPOTECARIO", "contrast": "payments",
    }])
    store = Store(tmp_path / "close.sqlite3")
    preferences = Preferences.parse({
        "location": "Ciudad de prueba", "timezone": "America/Bogota", "currency": "COP",
        "accounts": ["Tarjeta A"], "excluded_accounts": [], "transfer_label": "Familiar",
        "ask_savings": True, "ask_people": True, "approved_senders": ["avisos@example.test"],
        "categories": categories + ["Vivienda"], "confidential_confirmed": True,
    })
    store.configure(preferences.to_dict())
    statements = [
        st.parse("HIPOTECARIO", "202601", mortgage_text("2026/01/31", "2026/01/25", "1,500,000.53")),
        st.parse("HIPOTECARIO", "202602", mortgage_text("2026/02/28", "2026/02/25", "1,500,000.53")),
    ]
    report = st.reconcile(statements, [], date(2026, 1, 1))
    store.record_statements(report.checks(), [st.missing_event(c, "Otros gastos", "Otros ingresos") for c in report.missing])
    lines = app.import_credit_ledgers(store, tmp_path, preferences)
    assert "cuadra con 1 periodos" in lines[0].line and "2 cuotas del extracto reemplazadas" in lines[0].line
    rows = [r for r in store.state()["transactions"] if r["id"].startswith("ledger:")]
    assert [(r["day"], r["amount_minor"], r["category"]) for r in rows] == [("2026-02-26", 150000053, "Vivienda")]
    assert "pagado desde tu cuenta" in rows[0]["reason"]
    store.set_payroll_deduction("titular1", "3344")
    store.decide(rows[0]["id"], "family")
    assert not any(r["id"].startswith("payroll") for r in store.state()["transactions"])  # not a payroll credit


def test_a_credit_is_settled_only_while_its_register_covers_the_last_balance(setup):
    paid = [["", 3, datetime(2026, 2, 15), 8000000, 7000000, 1000000, 0, 0, 8000000]]
    folder, store, preferences = setup(ROWS[:-1] + paid)

    def settled():
        return [
            (row["owner"], row["period_end"], row["balance_minor"]) for row in store.state()["statement_checks"]
            if row["identity"].startswith("ledger-settled:")
        ]

    for _ in range(2):  # the zero balance is never taken for a statement to check against
        [credit] = app.import_credit_ledgers(store, folder, preferences)
        assert "cuadra con 1 periodos" in credit.line
        assert settled() == [("titular1", "2026-02-15", 0)]
    with store.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM audit WHERE action='credit-settled'").fetchone()[0] == 1

    [config] = credit_ledger.load_configs()
    book = load_workbook(config.path)
    for column, value in (("E", 6999000), ("I", 7999000)):  # 1,000 pesos short of the balance
        book.active[f"{column}{book.active.max_row}"] = value
    book.save(config.path)
    app.import_credit_ledgers(store, folder, preferences)
    assert settled() == []


def test_the_terminal_sums_up_each_source_and_flags_what_needs_review(tmp_path, monkeypatch, preferences):
    monkeypatch.setattr(app, "reconcile_statements", lambda *args, **kwargs: {
        "statements": 152, "matched": 1915, "imported": 2, "duplicates": 3})
    monkeypatch.setattr(app, "import_credit_ledgers", lambda *args: [
        app.CreditImport("7736", 0, "Credito *7736: 26 pagos leidos; 0 nuevos."),
        app.CreditImport("9055", 0, "Credito *9055: 21 pagos leidos; 0 nuevos."),
        app.CreditImport("2366", 1, "Credito *2366: 12 pagos leidos; 1 nuevos."),
        app.CreditImport("1111", 1, "Credito *1111: 5 pagos leidos; 1 quitados.", 1),
    ])
    monkeypatch.setattr(app, "import_invesbot_reports", lambda *args: app.InvesbotImport(
        8, 1, ["Invesbot Abono casa (titular1): 8 informes leídos; 1 aportes contados de nuevo."],
        ["Invesbot Abono casa: el informe de julio cuenta más aportes que los registrados; revisa el panel."],
    ))
    monkeypatch.setattr(app, "refresh_reconciled_coverage", lambda *args: None)
    update_close(statement_senders=[])
    update_close(credit_ledgers=[{
        "owner": "titular1", "suffix": "4444", "name": "x", "path": "x.xlsx", "sheet": "Hoja1"}])
    screen = io.StringIO()
    monkeypatch.setattr(sys, "stdout", screen)
    with run_log(tmp_path, "scan") as path:
        app.run_complements(None, tmp_path, {}, preferences, date(2026, 3, 1))
    monkeypatch.undo()
    assert screen.getvalue().splitlines() == [
        "Extractos: 152 leidos.",
        "Atencion: 2 movimientos solo estan en los extractos; quedan pendientes en Decision.",
        "Atencion: 3 compras del extracto se parecen a otra ya registrada; revisalas en Decision.",
        "Creditos *7736 y *9055: cuadran con el banco; sin cambios.",
        "Credito *2366: 12 pagos leidos; 1 nuevos.",
        "Atencion: Credito *1111: 5 pagos leidos; 1 quitados.",
        "Invesbot: 8 informes leidos; 1 aportes contados de nuevo.",
        "Atencion: Invesbot Abono casa: el informe de julio cuenta más aportes que los registrados; revisa el panel.",
    ]
    log = path.read_text(encoding="utf-8")
    # The full lines stay in the run log.
    assert log.count("Credito *2366") == 1 and log.count("Credito *1111") == 1
    assert "1915 coinciden con los avisos" in log and "Credito *7736: 26 pagos leidos" in log
    assert "Invesbot Abono casa (titular1): 8 informes" in log


@pytest.mark.parametrize("start,today,since", [
    (date(2026, 1, 1), date(2026, 12, 28), date(2026, 1, 1)),
    # An import of a new year still reads the statements of the last one, which arrive late.
    (date(2027, 1, 1), date(2027, 1, 2), date(2026, 1, 1)),
    (date(2027, 1, 1), date(2027, 3, 31), date(2026, 1, 1)),
    (date(2027, 1, 1), date(2027, 4, 1), date(2027, 1, 1)),
    (date(2026, 12, 1), date(2027, 6, 1), date(2026, 1, 1)),  # an older start asked for
])
def test_statements_of_the_last_year_are_read_during_the_first_quarter(start, today, since):
    assert app.statements_since(start, today) == since


def test_after_a_scan_statements_then_registers_run_when_configured(tmp_path, monkeypatch, preferences):
    calls = []
    monkeypatch.setattr(app, "reconcile_statements", lambda *args, **kwargs: calls.append("extractos") or {
        "statements": 0, "matched": 0, "imported": 0, "duplicates": 0})
    monkeypatch.setattr(app, "import_credit_ledgers", lambda *args: calls.append("registros") or [])
    monkeypatch.setattr(app, "refresh_reconciled_coverage", lambda *args: calls.append("conciliacion"))
    update_close()  # a configuration with neither statements nor registers
    app.run_complements(None, tmp_path, {}, None, date(2026, 3, 1))
    assert calls == ["conciliacion"]  # nothing configured: only the coverage check
    calls.clear()
    update_close(statement_senders=[])
    update_close(credit_ledgers=[{
        "owner": "titular1", "suffix": "4444", "name": "x", "path": "x.xlsx", "sheet": "Hoja1"}])
    app.run_complements(None, tmp_path, {}, preferences, date(2026, 3, 1))
    assert calls == ["extractos", "registros", "conciliacion"]


def test_a_scan_that_starts_later_passes_the_start_of_the_statements(tmp_path, monkeypatch, preferences):
    starts = []
    monkeypatch.setattr(app, "reconcile_statements", lambda *args: starts.append(args[-1]) or {
        "statements": 0, "matched": 0, "imported": 0, "duplicates": 0})
    monkeypatch.setattr(app, "refresh_reconciled_coverage", lambda *args: None)
    monkeypatch.setattr(app, "statements_since", lambda start, today: date(start.year - 1, 1, 1))
    update_close(statement_senders=[])
    app.run_complements(None, tmp_path, {}, preferences, date(2027, 1, 1))
    assert starts == [date(2026, 1, 1)]


# ---------------------------------------------------------------- every refusal of a register


BASE = {"owner": "titular1", "suffix": "4444", "name": "Carro", "path": "pagos.xlsx", "sheet": "Hoja1"}


@pytest.mark.parametrize("raw,error", [
    ("no es un objeto", "debe ser un objeto"),
    ({**BASE, "path": "pagos.csv"}, "libro .xlsx"),
    ({**BASE, "sheet": ""}, "Faltan owner"),
    ({**BASE, "bonus_months": [13]}, "bonus_months"),
    ({**BASE, "category": " "}, "category debe ser"),
    ({**BASE, "product": "OTRO"}, "product debe ser"),
    ({**BASE, "payroll": "si"}, "product debe ser"),
    ({**BASE, "contrast": "saldo"}, "product debe ser"),
])
def test_an_invalid_register_setting_is_refused(raw, error):
    with pytest.raises(credit_ledger.LedgerError, match=error):
        credit_ledger.LedgerConfig.parse(raw)


def test_the_register_list_must_be_a_list(tmp_path):
    update_close(credit_ledgers=BASE)
    with pytest.raises(credit_ledger.LedgerError, match="debe ser una lista"):
        credit_ledger.load_configs()


def _register(tmp_path, rows, sheet="Hoja1"):
    book = Workbook()
    book.active.title = sheet
    for row in rows:
        book.active.append(row)
    book.save(tmp_path / "pagos.xlsx")
    return credit_ledger.LedgerConfig.parse({**BASE, "path": str(tmp_path / "pagos.xlsx")})


def test_a_register_without_its_sheet_or_headers_is_refused(tmp_path):
    with pytest.raises(credit_ledger.LedgerError, match="no tiene la hoja"):
        credit_ledger.read_payments(_register(tmp_path, [HEADER], sheet="Otra"))
    with pytest.raises(credit_ledger.LedgerError, match="encabezados esperados"):
        credit_ledger.read_payments(_register(tmp_path, [["Fecha"]] * 3))  # ends before ten rows
    with pytest.raises(credit_ledger.LedgerError, match="encabezados esperados"):
        credit_ledger.read_payments(_register(tmp_path, [["Fecha"]] * 12))  # stops looking at row ten


def test_a_row_that_does_not_add_up_or_has_text_is_refused(tmp_path):
    rows = [HEADER, ["", 1, datetime(2026, 1, 15), 1, 0, 300000, 50000, 5000, 999999]]
    with pytest.raises(credit_ledger.LedgerError, match="no suman el total"):
        credit_ledger.read_payments(_register(tmp_path, rows))
    rows = [HEADER, ["", 1, datetime(2026, 1, 15), 1, 0, "mucho", 0, 0, 10]]
    with pytest.raises(credit_ledger.LedgerError, match="valor no numerico"):
        credit_ledger.read_payments(_register(tmp_path, rows))


def test_empty_cells_count_as_zero_and_payments_are_contrasted_with_the_statement(tmp_path):
    rows = [HEADER, ["", 1, datetime(2026, 1, 15), 1, None, 300000.5, 50000, None, 350000.5]]
    [payment] = credit_ledger.read_payments(_register(tmp_path, rows))
    assert (payment.capital_minor, payment.insurance_minor, payment.total_minor) == (30000050, 0, 35000050)
    problems = credit_ledger.contrast_payments([payment], [("2026-01-01", 0), ("2026-01-31", 100)])
    assert problems == ["2026-01-31: el registro paga 350,000 y el extracto lista 1"]


def test_a_payroll_income_leaves_when_its_register_payment_stops_counting(setup):
    folder, store, preferences = setup()
    app.import_credit_ledgers(store, folder, preferences)
    store.set_payroll_deduction("titular1", "4444")
    first = ledger_rows(store)[0]
    store.decide(first["id"], "family", "Compras")
    assert any(row["id"] == "payroll:" + first["id"] for row in store.state()["transactions"])
    store.decide(first["id"], "exclude")
    assert not any(row["id"] == "payroll:" + first["id"] for row in store.state()["transactions"])


def test_a_decided_payment_removed_from_the_register_without_a_nearby_heir_is_just_removed(setup):
    folder, store, preferences = setup()
    app.import_credit_ledgers(store, folder, preferences)
    first, *others = ledger_rows(store)
    store.decide(first["id"], "family", "Compras")
    for other in others:  # nothing pending is left to inherit the decision
        store.decide(other["id"], "exclude")
    rows = [list(row) for row in ROWS]
    del rows[2]  # the first payment is gone and no payment of its period replaces it
    rows[3][5] += 300000
    rows[3][8] += 355000
    rows[3][6] += 50000
    rows[3][7] += 5000
    save_rows(folder, rows)
    app.import_credit_ledgers(store, folder, preferences)
    assert first["id"] not in {row["id"] for row in store.state()["transactions"]}
    with store.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM audit WHERE action='ledger-correction'").fetchone()[0] == 0
