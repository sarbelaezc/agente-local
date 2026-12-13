"""Bank statements: parsing, reconciliation and import, with fictitious text only."""
from __future__ import annotations

import base64
import io
import re
from contextlib import contextmanager
from dataclasses import replace
from datetime import date, datetime, timezone

import pytest
from playwright.sync_api import expect
from pypdf import PdfWriter

from builders import movement, statement_line
from monthly_close import invesbot
from monthly_close import main as app
from monthly_close import statements as st
from monthly_close.domain import UNVERIFIED_NOTE, Preferences
from monthly_close.extraction import Mail, extract
from monthly_close.gmail_reader import GmailSourceReader
from monthly_close.graph_reader import GraphSourceReader
from monthly_close.outlook import OutlookError, StatementFile
from monthly_close.rule_suggestions import CategoryHistory, propose_purchase_categories
from monthly_close.store import DUPLICATE_NOTE, Store
from shared.config import secrets_path
from shared.local_model import LocalModelError
from tests.local_config import update_close, write_secrets

SAVINGS = """Extracto de cuenta
DESDE: 2026/01/01 HASTA: 2026/03/31
CUENTA DE AHORROS
NÚMERO 12345670001
SALDO ANTERIOR $ 1,000,000.00 SALDO PROMEDIO $ 900,000
TOTAL ABONOS $ 300,000.25 CUENTAS X COBRAR $ .00
TOTAL CARGOS $ 350,000.00 VALOR INTERESES PAGADOS $ .25
SALDO ACTUAL $ 950,000.25 RETEFUENTE $ .00
FECHA DESCRIPCIÓN SUCURSAL DCTO. VALOR SALDO
2/01 PAGO PSE EMPRESA FICTICIA -100,000.00 900,000.00
5/01 PAGO SUC VIRT TC MASTER DOLAR -50,000.00 850,000.00
6/01 TRASLADO A FONDO DE INVERSION -200,000.00 650,000.00
9/02 ABONO INTERESES AHORROS .25 650,000.25
10/03 TRANSFERENCIA DESDE PERSONA FICTICIA 300,000.00 950,000.25
"""
CARD = """TARJETA: ************0002
INFORMACIÓN DE LA TARJETA *0002
Moneda de cuenta en: PESOS
1234 TIENDA FICTICIA 03/01/2026 $ 45.000,00 1/1 $ 45.000,00 0,0000 % 0,0000 % $ 0,00
1234 TIENDA FICTICIA 03/01/2026 $ 45.000,00 1/1 $ 45.000,00 0,0000 % 0,0000 % $ 0,00
TRASLADO SALDO A DIFERIR 04/01/2026 $ -1.000,00 $ -1.000,00 $ 0,00
ABONO SUCURSAL VIRTUALC24280 06/01/2026 $ -50.000,00 $ -50.000,00 $ 0,00
CUOTA DE MANEJO000000 02/01/2026 $ 35.672,00 1/1 $ 35.672,00 0,0000 % 0,0000 % $ 0,00
Moneda de cuenta en: DÓLARES
5678 SERVICIO FICTICIO 08/01/2026 $ 12,34 1/1 $ 12,34 0,0000 % 0,0000 % $ 0,00
movimientos
"""
FUND = """FONDO DE INVERSIÓN COLECTIVA
CUENTA DE INVERSIÓN: 9876543210003
DESDE: 20260101 HASTA: 20260131
SALDO ANTERIOR ADICIONES RETIROS
VALOR EN PESOS VALOR EN UNIDADES VALOR EN PESOS VALOR EN PESOS
1.000.000,00 10,00000000 200.000,00 0,00
RENDIMIENTOS RETENCIÓN NUEVO SALDO
VALOR EN PESOS VALOR EN PESOS VALOR EN PESOS VALOR EN UNIDADES
5.000,00 50,00 1.204.950,00 12,00000000
20260106 ADICION 200.000,00 2,00000000 1.200.000,00
20260131 RENDIMIENTOS 5.000,00 0,05000000 1.205.000,00
"""
CREDIT = """OBLIGACIÓN Nº: 5550004444
FECHA DE PAGO: 15/02/2026
CONCEPTO ABONO ANTERIOR CUOTA A PAGAR
ABONO A CAPITAL 400,000.00 401,000.00
TOTAL 450,000.00 451,000.00
FECHA CORTE EXTRACTO 2/05/2026
SALDO DE CAPITAL 9,000,000.00
"""
MORTGAGE = """EXTRACTO DE CRÉDITO HIPOTECARIO
2026/02/15 2026/01/31 $ 1,500,000.00 $ 150,000,000.00
NÚMERO DE CRÉDITO
11122233344
2026/01/15 PAGO CUOTA 1,000,000.00 480,000.00 0.00 20,000.00 0.00 0.00 0.00 0.00 1,500,000.00
"""


@pytest.fixture
def preferences(make_preferences) -> Preferences:
    return make_preferences()  # no excluded accounts


@pytest.fixture
def store(tmp_path, preferences) -> Store:
    store = Store(tmp_path / "close.sqlite3")
    store.configure(preferences.to_dict())
    return store


def test_savings_statement_is_read_and_checked_by_running_balance():
    statement = st.parse("CTA_AHORROS", "202603", SAVINGS)
    assert (statement.suffix, statement.period_end) == ("0001", date(2026, 3, 31))
    assert [(m.day.isoformat(), m.amount_minor, m.hint) for m in statement.movements] == [
        ("2026-01-02", 10000000, "unknown"), ("2026-01-05", 5000000, "card_payment"),
        ("2026-01-06", 20000000, "investment"), ("2026-02-09", -25, "income"),
        ("2026-03-10", -30000000, "income"),
    ]
    broken = SAVINGS.replace("850,000.00", "851,000.00")
    with pytest.raises(st.StatementError, match="saldo corrido"):
        st.parse("CTA_AHORROS", "202603", broken)


def test_savings_statement_with_lines_left_out_stops():
    """The real case: from page two on, rows were not read and nothing complained."""
    last = "10/03 TRANSFERENCIA DESDE PERSONA FICTICIA 300,000.00 950,000.25\n"
    with pytest.raises(st.StatementError, match="no cuadran con su resumen"):
        st.parse("CTA_AHORROS", "202603", SAVINGS.replace(last, ""))
    with pytest.raises(st.StatementError, match="resumen de saldos"):
        st.parse("CTA_AHORROS", "202603", SAVINGS.replace("SALDO ACTUAL", "SALDO"))


def test_only_the_savings_statement_is_read_in_layout_mode(monkeypatch, tmp_path, store, preferences):
    modes = []
    monkeypatch.setattr(st, "parse", lambda product, period, text: (_ for _ in ()).throw(st.StatementError("x")))

    def decrypt(content, password, layout=False, reading=None, isolated=False):
        modes.append((content.decode(), layout))
        return ""

    monkeypatch.setattr(st, "decrypt_text", decrypt)
    box = app.load_mailboxes({})[0]
    for name in ("Extracto_1_202603_CTA_AHORROS_0001.pdf", "Extracto_1_202603_TARJETA_AMEX_0002.pdf"):
        with pytest.raises(ValueError):
            app._read_statement(StatementFile(name, name.encode(), RECEIVED), {"titular1": "clave"}, date(2026, 1, 1), box)
    assert modes == [("Extracto_1_202603_CTA_AHORROS_0001.pdf", True), ("Extracto_1_202603_TARJETA_AMEX_0002.pdf", False)]


def test_card_statement_keeps_currency_sections_and_skips_internal_lines():
    statement = st.parse("TARJETA_MASTERCARD", "202601", CARD)
    assert statement.suffix == "0002"
    assert [(m.description, m.amount_minor, m.currency, m.hint) for m in statement.movements] == [
        ("TIENDA FICTICIA", 4500000, "COP", "purchase"),
        ("ABONO SUCURSAL VIRTUAL", -5000000, "COP", "card_payment"),
        ("CUOTA DE MANEJO", 3567200, "COP", "purchase"),
        ("SERVICIO FICTICIO", 1234, "USD", "purchase"),
    ]


def test_card_references_keep_distinct_purchases_and_their_existing_ids(store):
    text = "TARJETA: ************0002\nMoneda de cuenta en: PESOS\nmovimientos\n"
    text += "\n".join(
        f"1234 TIENDA FICTICIAC{reference} 03/01/2026 $ 45.000,00"
        for reference in ("12345", "54321", "12345")
    )
    card = st.parse("TARJETA_MASTERCARD", "202601", text)
    assert [(m.description, m.amount_minor) for m in card.movements] == [
        ("TIENDA FICTICIA", 4500000), ("TIENDA FICTICIA", 4500000),
    ]
    report = st.reconcile([card], [], date(2026, 1, 1))
    events = [st.missing_event(c, "Compras", "Otros ingresos") for c in report.missing]
    legacy = st.Candidate(card, st.Movement(date(2026, 1, 3), "TIENDA FICTICIA", 4500000, "COP", "purchase"))
    assert events[0]["id"] == st.line_id(legacy)
    assert len({event["id"] for event in events}) == 2
    assert store.record_statements(report.checks(), events) == 2
    store.decide(events[0]["id"], "family", "Compras")
    again = st.reconcile([card], store.state()["transactions"], date(2026, 1, 1))
    assert len(again.matched) == 2 and again.missing == []
    assert next(r for r in store.state()["transactions"] if r["id"] == events[0]["id"])["decision"] == "family"


@pytest.mark.parametrize("amount", ["45000", "45.000,0", "45.000,000", ""])
def test_an_unreadable_card_amount_stops_even_when_other_rows_are_valid(amount):
    with pytest.raises(st.StatementError, match="Importe"):
        st.parse("TARJETA_MASTERCARD", "202601", CARD.replace("45.000,00", amount, 1))


@pytest.mark.parametrize("descriptions", [
    ("TIENDA A", "TIENDA B"), ("TIENDAC12345", "TIENDAC54321"),
])
def test_overlapping_card_statements_keep_distinct_merchants_or_references(descriptions):
    cards = [
        st.parse("TARJETA_MASTERCARD", period,
                 f"TARJETA: ************0002\nMoneda de cuenta en: PESOS\n"
                 f"1234 {description} 03/01/2026 $ 45.000,00")
        for period, description in zip(("202601", "202602"), descriptions)
    ]
    candidates = st.pair_internal(cards)
    assert len(candidates) == 2 and len({st.line_id(c) for c in candidates}) == 2
    assert [c.statement for c in candidates] == cards


def test_internal_pairing_never_removes_another_owners_movement():
    day = date(2026, 1, 3)
    savings = st.Statement("CTA_AHORROS", "0001", day, day, [
        st.Movement(day, "PAGO TARJETA", 100, "COP", "card_payment"),
    ])
    card = st.Statement("TARJETA_MASTERCARD", "0002", day, day, [
        st.Movement(day, "ABONO", -100, "COP", "card_payment"),
    ], owner="titular2")
    assert len(st.pair_internal([savings, card])) == 2


def test_fund_credit_and_mortgage_statements_keep_balances():
    fund = st.parse("FIDUCUENTA", "202601", FUND)
    assert fund.balance_minor == 120495000
    assert [(m.amount_minor, m.hint) for m in fund.movements] == [(20000000, "investment")]
    credit = st.parse("CREDITO", "202602", CREDIT)
    assert (credit.suffix, credit.balance_minor, credit.period_end) == ("4444", 900000000, date(2026, 2, 5))
    assert [(m.amount_minor, m.hint) for m in credit.movements] == [(45000000, "loan")]
    mortgage = st.parse("HIPOTECARIO", "202601", MORTGAGE)
    assert (mortgage.suffix, mortgage.balance_minor) == ("3344", 15000000000)
    assert [(m.day.isoformat(), m.amount_minor) for m in mortgage.movements] == [("2026-01-15", 150000000)]
    with pytest.raises(st.StatementError):
        st.parse("CREDITO", "202602", "texto sin formato")


def test_same_money_in_two_statements_is_counted_once():
    statements = [
        st.parse("CTA_AHORROS", "202603", SAVINGS),
        st.parse("TARJETA_MASTERCARD", "202601", CARD),
        st.parse("FIDUCUENTA", "202601", FUND),
    ]
    candidates = st.pair_internal(statements)
    savings = [c.movement.description for c in candidates if c.statement.product == "CTA_AHORROS"]
    # The card payment and the fund addition are kept from the card and fund statements.
    assert "PAGO SUC VIRT TC MASTER DOLAR" not in savings and "TRASLADO A FONDO DE INVERSION" not in savings
    assert len(candidates) == 5 + 4 + 1 - 2


def row(event_id: str, day: str, amount: int, currency: str = "COP", owner: str = "titular1") -> dict:
    return {"id": event_id, "day": day, "amount_minor": amount, "currency": currency, "owner": owner}


def test_reconcile_matches_known_movements_once_and_from_the_start_date():
    card = st.parse("TARJETA_MASTERCARD", "202601", CARD)
    rows = [row("a", "2026-01-05", 4500000), row("b", "2026-01-04", 4500000), row("m", "2026-01-03", 1234, "USD", "titular2")]
    report = st.reconcile([card], rows, date(2026, 1, 1))
    assert [(c.movement.description, matched) for c, matched in report.matched] == [("TIENDA FICTICIA", "b")]
    assert [c.movement.description for c in report.missing] == ["CUOTA DE MANEJO", "ABONO SUCURSAL VIRTUAL", "SERVICIO FICTICIO"]
    assert st.reconcile([card], rows, date(2026, 1, 7)).missing[0].movement.description == "SERVICIO FICTICIO"
    check = report.checks()[0]
    assert (check["movements"], check["matched"], check["missing"]) == (4, 1, 3)


def purchase(event_id: str, day: str, amount: int, merchant: str, **changes) -> dict:
    return {
        "id": event_id, "message_id": "m-" + event_id, "day": day, "merchant": merchant, "account": "Tarjeta A",
        "amount_minor": amount, "currency": "COP", "category": "Compras", "kind": "purchase",
        "decision": None, "reason": "Revisar.", **changes,
    }


def test_a_purchase_the_statement_shows_once_in_another_currency_is_a_duplicate():
    card = st.parse("TARJETA_MASTERCARD", "202601", CARD)
    rows = [
        {**purchase("dup", "2026-01-08", 4567800, "SERVICIO FICTICIO E"), "owner": "titular1"},
        # Another merchant, or the same one too many days away, is never taken for it.
        {**purchase("other", "2026-01-08", 4567800, "OTRA TIENDA"), "owner": "titular1"},
        {**purchase("far", "2026-01-02", 4567800, "SERVICIOFICTICIO"), "owner": "titular1"},
    ]
    report = st.reconcile([card], rows, date(2026, 1, 1))
    assert [(c.movement.description, line, twin) for c, line, twin in report.twins] == [
        ("SERVICIO FICTICIO", st.line_id(next(c for c in report.missing if c.movement.currency == "USD")), "dup"),
    ]


def test_a_purchase_like_one_of_the_statement_waits_for_a_person_and_is_asked_once(store):
    card = st.parse("TARJETA_MASTERCARD", "202601", CARD)
    # The line was imported by an earlier run, before duplicates were looked for.
    first = st.reconcile([card], [], date(2026, 1, 1))
    store.record_statements(first.checks(), [st.missing_event(c, "Otros gastos", "Otros ingresos") for c in first.missing])
    store.import_message("m-dup", [purchase("dup", "2026-01-08", 4567800, "SERVICIO FICTICIO")])
    store.decide("dup", "personal", "Compras")
    again = st.reconcile([card], store.state()["transactions"], date(2026, 1, 1))
    line = st.line_id(next(c for c in first.missing if c.movement.currency == "USD"))
    assert [(found, twin) for _, found, twin in again.twins] == [(line, "dup")]
    pairs = [(found, twin) for _, found, twin in again.twins]
    assert store.new_twins(pairs) == pairs
    store.record_statements(again.checks(), [], pairs)
    rows = {row["id"]: row for row in store.state()["transactions"]}
    # Nothing is decided: the purchase keeps its decision and the statement line waits.
    assert (rows["dup"]["decision"], rows["dup"]["amount_minor"]) == ("personal", 4567800)
    assert (rows[line]["decision"], rows[line]["currency"]) == (None, "USD")
    assert rows["dup"]["note"].startswith("Posible duplicado de la compra del extracto, 12,34 USD")
    assert rows[line]["note"].startswith("Posible duplicado de la compra que no está en el extracto, 45.678,00 COP")
    # No rule decides it either.
    store.add_rule("SERVICIO FICTICIO", "Compras", "personal")
    assert {row["id"]: row for row in store.state()["transactions"]}[line]["decision"] is None
    # A later run does not ask about the same pair again.
    assert store.new_twins(pairs) == []


def test_a_statement_line_left_out_by_a_person_is_not_asked_about(store):
    store.import_message("m", [purchase("line", "2026-01-08", 100, "TIENDA"), purchase("twin", "2026-01-08", 200, "TIENDA")])
    store.decide("line", "exclude")
    assert store.new_twins([("line", "twin")]) == []


def test_statement_movements_enter_pending_audited_and_only_once(store):
    card = st.parse("TARJETA_MASTERCARD", "202601", CARD)
    report = st.reconcile([card], [], date(2026, 1, 1))
    events = [st.missing_event(c, "Otros gastos", "Otros ingresos") for c in report.missing]
    assert store.record_statements(report.checks(), events) == 4
    assert store.record_statements(report.checks(), events) == 0
    rows = store.state()["transactions"]
    # Only the card's own-payment wording is decided (No cuenta); everything else waits.
    assert {(r["merchant"], r["decision"]) for r in rows if r["decision"] is not None} == {
        ("ABONO SUCURSAL VIRTUAL", "exclude"),
    }
    assert {r["kind"] for r in rows} == {"purchase", "card_payment"}
    assert store.state()["statement_checks"][0]["missing"] == 4
    with store.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM audit WHERE action='statement-import'").fetchone()[0] == 4
    with pytest.raises(ValueError, match="pendiente"):
        store.record_statements([], [{**events[0], "id": "stmt:x", "decision": "personal"}])


def test_the_persons_rules_decide_statement_movements_except_possible_duplicates(store):
    store.add_rule("TIENDA FICTICIA", "Compras", "personal")
    card = st.parse("TARJETA_MASTERCARD", "202601", CARD)
    report = st.reconcile([card], [], date(2026, 1, 1))
    events = [st.missing_event(c, "Otros gastos", "Otros ingresos") for c in report.missing]
    store.record_statements(report.checks(), events)
    rows = [r for r in store.state()["transactions"] if "TIENDA FICTICIA" in r["merchant"]]
    assert rows and {(r["decision"], r["category"]) for r in rows} == {("personal", "Compras")}
    with store.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM audit WHERE action='decision-rule'").fetchone()[0] == len(rows)


def test_loan_instalment_counts_only_as_personal_family_or_nothing(store):
    mortgage = st.parse("HIPOTECARIO", "202601", MORTGAGE)
    report = st.reconcile([mortgage], [], date(2026, 1, 1))
    store.record_statements(report.checks(), [st.missing_event(c, "Otros gastos", "Otros ingresos") for c in report.missing])
    loan = store.state()["transactions"][0]
    with pytest.raises(ValueError, match="cuota"):
        store.decide(loan["id"], "investment")
    store.decide(loan["id"], "family")
    assert "familiar 1500000.00" in store.summary("2026-01")
    assert store.state()["statement_checks"][0]["balance_minor"] == 15000000000


def test_encrypted_pdf_is_read_in_memory_with_the_password():
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    writer.encrypt("clave-ficticia", algorithm="AES-256")
    buffer = io.BytesIO()
    writer.write(buffer)
    assert st.decrypt_text(buffer.getvalue(), "clave-ficticia") == ""
    with pytest.raises(st.StatementError, match="contrase"):
        st.decrypt_text(buffer.getvalue(), "otra")


def test_a_statement_with_too_many_pages_or_too_much_text_is_refused(monkeypatch):
    writer = PdfWriter()
    for _ in range(3):
        writer.add_blank_page(100, 100)
    buffer = io.BytesIO()
    writer.write(buffer)
    monkeypatch.setattr(st, "MAX_PDF_PAGES", 2)
    with pytest.raises(st.StatementError, match="páginas"):
        st.decrypt_text(buffer.getvalue(), "")
    monkeypatch.setattr(st, "MAX_PDF_PAGES", 3)
    monkeypatch.setattr(st, "MAX_PDF_TEXT", -1)
    with pytest.raises(st.StatementError, match="texto"):
        st.decrypt_text(buffer.getvalue(), "")


RECEIVED = "2026-02-01T00:00:00+00:00"


class FakeClient:
    def __init__(self, sender: str):
        self.sender = sender

    def get_json(self, url, params=None):
        if url.endswith("/me/messages"):
            assert "from/emailAddress/address eq 'banco@example.test'" in params["$filter"]
            return {"value": [{"id": "m1", "from": {"emailAddress": {"address": self.sender}}, "receivedDateTime": "2026-02-01T00:00:00Z"}]}
        if url.endswith("/attachments"):
            return {"value": [
                {"id": "a1", "name": "Extracto_1_202601_TARJETA_MASTERCARD_0002.pdf", "size": 10},
                {"id": "a2", "name": "foto.png", "size": 10},
            ]}
        return {"@odata.type": "#microsoft.graph.fileAttachment", "contentBytes": base64.b64encode(b"%PDF").decode()}


def test_statement_files_only_come_from_the_approved_sender():
    since = datetime(2026, 1, 1, tzinfo=timezone.utc)
    reader = GraphSourceReader(FakeClient("banco@example.test"), ["avisos@example.test"])
    files = list(reader.statement_files("banco@example.test", since, st.FILE_NAME, st.MAX_PDF_BYTES))
    assert files == [StatementFile("Extracto_1_202601_TARJETA_MASTERCARD_0002.pdf", b"%PDF", RECEIVED, False)]
    other = GraphSourceReader(FakeClient("otro@example.test"), ["avisos@example.test"])
    with pytest.raises(OutlookError, match="otro remitente"):
        list(other.statement_files("banco@example.test", since, st.FILE_NAME, st.MAX_PDF_BYTES))


class FakeGmailStatements:
    """Gmail answers for one statement e-mail; the PDF sits two levels deep."""

    def __init__(self, sender: str, size: int = 4, data: object = "JVBERg", from_header: str | None = None,
                 attached: bool = True, answered_id: str = "g1"):
        self.sender, self.size, self.data, self.urls = sender, size, data, []
        self.from_header = from_header or f"Banco <{sender}>"
        self.attached, self.answered_id = attached, answered_id

    def get_json(self, url, params=None):
        self.urls.append(url)
        if url.endswith("/messages"):
            assert params["q"].startswith('from:("banco@example.test") has:attachment after:')
            return {"messages": [{"id": "g1"}]}
        if url.endswith("/attachments/att-1"):
            return {"data": self.data}
        assert params["format"] == "full" and "data" not in params["fields"]  # never the message text
        statement = {"attachmentId": "att-1", "size": self.size} if self.attached else {"size": self.size}
        return {"id": self.answered_id, "internalDate": "1769904000000", "payload": {
            "headers": [{"name": "From", "value": self.from_header}],
            "parts": [{"filename": "", "body": {"size": 10}, "parts": [
                {"filename": "Extracto_1_202601_TARJETA_VISA_0002.pdf", "body": statement},
                {"filename": "logo.png", "body": {"attachmentId": "att-2", "size": 10}},
            ]}],
        }}


def test_gmail_statement_files_only_come_from_the_approved_sender():
    since = datetime(2026, 1, 1, tzinfo=timezone.utc)
    client = FakeGmailStatements("banco@example.test")
    reader = GmailSourceReader(client, ["avisos@example.test"])
    files = list(reader.statement_files("banco@example.test", since, st.STATEMENT_NAME, st.MAX_PDF_BYTES))
    assert files == [StatementFile("Extracto_1_202601_TARJETA_VISA_0002.pdf", b"%PDF", RECEIVED, False)]
    assert not any(url.endswith("att-2") for url in client.urls)  # other attachments are not downloaded
    large = GmailSourceReader(FakeGmailStatements("banco@example.test", size=st.MAX_PDF_BYTES + 1), ["avisos@example.test"])
    [left_out] = large.statement_files("banco@example.test", since, st.STATEMENT_NAME, st.MAX_PDF_BYTES)
    assert left_out.content is None and "demasiado grande" in left_out.problem


@pytest.mark.parametrize(("sender", "since", "data", "limit", "error", "message"), [
    ('banco"@example.test', datetime(2026, 1, 1, tzinfo=timezone.utc), "JVBERg", 10, ValueError, "Remitente"),
    ("banco@example.test", datetime(2026, 1, 1), "JVBERg", 10, ValueError, "zona horaria"),
    ("banco@example.test", datetime(2026, 1, 1, tzinfo=timezone.utc), None, 10, OutlookError, "no reconocido"),
    ("banco@example.test", datetime(2026, 1, 1, tzinfo=timezone.utc), "J", 10, OutlookError, "no valido"),
])
def test_gmail_statement_files_refuse_what_cannot_be_verified(sender, since, data, limit, error, message):
    reader = GmailSourceReader(FakeGmailStatements("banco@example.test", data=data), ["avisos@example.test"])
    with pytest.raises(error, match=message):
        list(reader.statement_files(sender, since, st.STATEMENT_NAME, limit))


@pytest.mark.parametrize("from_header", [
    "Otro <otro@example.test>",
    '"banco@example.test" <otro@example.test>',  # Gmail's from: search also finds a display name
    "Banco <banco@example.test>, Otro <otro@example.test>",
])
def test_a_gmail_mail_not_exactly_from_the_statement_sender_is_skipped(from_header):
    since = datetime(2026, 1, 1, tzinfo=timezone.utc)
    client = FakeGmailStatements("banco@example.test", from_header=from_header)
    reader = GmailSourceReader(client, ["avisos@example.test"])
    assert list(reader.statement_files("banco@example.test", since, st.STATEMENT_NAME, st.MAX_PDF_BYTES)) == []
    assert not any("/attachments/" in url for url in client.urls)


def test_a_gmail_statement_given_inline_waits_and_another_message_stops():
    since = datetime(2026, 1, 1, tzinfo=timezone.utc)
    inline = GmailSourceReader(FakeGmailStatements("banco@example.test", attached=False), ["avisos@example.test"])
    [file] = inline.statement_files("banco@example.test", since, st.STATEMENT_NAME, st.MAX_PDF_BYTES)
    assert file.content is None and "dentro del correo" in file.problem
    wrong = GmailSourceReader(FakeGmailStatements("banco@example.test", answered_id="g2"), ["avisos@example.test"])
    with pytest.raises(OutlookError, match="otro correo"):
        list(wrong.statement_files("banco@example.test", since, st.STATEMENT_NAME, st.MAX_PDF_BYTES))


def test_gmail_statement_larger_than_it_declares_is_left_out():
    client = FakeGmailStatements("banco@example.test", data="JVBERi0xLjcK")
    since = datetime(2026, 1, 1, tzinfo=timezone.utc)
    [file] = GmailSourceReader(client, ["avisos@example.test"]).statement_files(
        "banco@example.test", since, st.STATEMENT_NAME, 4,
    )
    assert file.content is None and file.problem


TWO_MAILBOXES = {"mailboxes": [
    {"name": "titular1", "provider": "graph", "owner": "titular1"},
    {"name": "titular2", "provider": "gmail", "owner": "titular2", "verified": True},
]}


def run_reconcile(
    store, tmp_path, preferences, monkeypatch, texts, settings=None, by_mailbox=None, opens=None,
    tried=None, model=None, files=None, readings=None,
):
    """Reconcile with fake mailboxes; by_mailbox gives each mailbox its own attachment names.

    opens maps an attachment name to the only password that opens it; tried records
    which password each attachment was opened with, when given; files replaces the
    attachment a name gives; readings records the reading time each one was given.
    """
    update_close(statement_senders=["banco@example.test"])
    write_secrets({"titular1": "clave-titular1", "titular2": "clave-titular2"})
    tried = [] if tried is None else tried

    class Reader:
        def __init__(self, names):
            self.names = names

        def statement_files(self, sender, since, pattern, limit):
            for name in self.names:
                yield (files or {}).get(name) or StatementFile(name, name.encode(), RECEIVED)

    @contextmanager
    def fake_source(data_dir, settings, senders, box=None):
        yield Reader(list(texts) if by_mailbox is None else by_mailbox.get(box.name, []))

    monkeypatch.setattr(app, "open_source", fake_source)
    def decrypt(content, password, layout=False, reading=None, isolated=False):
        if readings is not None:
            readings.append((reading, isolated))
        name = content.decode()
        if opens and opens.get(name) != password:
            raise st.StatementError("La contraseña configurada no abre el extracto.")
        tried.append((name, password))
        return texts[name]

    monkeypatch.setattr(st, "decrypt_text", decrypt)
    # Tests never reach a real Ollama: this one recognises nothing, so only rules and
    # past decisions propose categories.
    class SilentModel:
        def __init__(self, url, model):
            pass

        def suggest_categories(self, merchants, categories, examples=None):
            return {"suggestions": []}

    monkeypatch.setattr(app, "OllamaJsonModel", model or SilentModel)
    settings = {"ollama_url": "http://127.0.0.1:11434", "ollama_model": "prueba", **(settings or {})}
    return app.reconcile_statements(store, tmp_path, settings, preferences, date(2026, 1, 1))


def test_each_mailbox_statements_reconcile_against_its_owners_movements(store, tmp_path, preferences, monkeypatch):
    store.import_message("m-1", [{
        "id": "visa-purchase", "message_id": "m-1", "day": "2026-01-03", "merchant": "TIENDA FICTICIA",
        "account": "Tarjeta A", "amount_minor": 4500000, "currency": "COP", "category": "Compras",
        "kind": "purchase", "decision": "personal", "reason": "sintetico",
    }], owner="titular2")
    texts = {"Extracto_1_202601_TARJETA_VISA_0002.pdf": CARD, "Extracto_1_202601_FIDUCUENTA_0003.pdf": FUND}
    tried = []
    result = run_reconcile(
        store, tmp_path, preferences, monkeypatch, texts, settings=TWO_MAILBOXES,
        by_mailbox={"titular1": ["Extracto_1_202601_FIDUCUENTA_0003.pdf"], "titular2": ["Extracto_1_202601_TARJETA_VISA_0002.pdf"]},
        tried=tried,
    )
    assert result["statements"] == 2 and result["matched"] == 1
    # Each mailbox's statements are opened only with its owner's password.
    assert sorted(tried) == [
        ("Extracto_1_202601_FIDUCUENTA_0003.pdf", "clave-titular1"),
        ("Extracto_1_202601_TARJETA_VISA_0002.pdf", "clave-titular2"),
    ]
    checks = {row["product"]: row["owner"] for row in store.state()["statement_checks"]}
    assert checks == {"TARJETA_VISA": "titular2", "FIDUCUENTA": "titular1"}
    owners = {row["account"]: row["owner"] for row in store.state()["transactions"] if row["id"].startswith("stmt:")}
    assert owners == {"Tarjeta de crédito Visa": "titular2", "Fiducuenta": "titular1"}


def test_reconciliation_stores_the_card_of_matched_and_imported_lines(store, tmp_path, preferences, monkeypatch):
    store.import_message("m-1", [{
        "id": "visa-purchase", "message_id": "m-1", "day": "2026-01-03", "merchant": "TIENDA FICTICIA",
        "account": "Tarjeta A", "amount_minor": 4500000, "currency": "COP", "category": "Compras",
        "kind": "purchase", "decision": "personal", "reason": "sintetico",
    }], owner="titular2")
    texts = {"Extracto_1_202601_TARJETA_VISA_0002.pdf": CARD, "Extracto_1_202601_FIDUCUENTA_0003.pdf": FUND}
    run_reconcile(
        store, tmp_path, preferences, monkeypatch, texts, settings=TWO_MAILBOXES,
        by_mailbox={"titular1": ["Extracto_1_202601_FIDUCUENTA_0003.pdf"], "titular2": ["Extracto_1_202601_TARJETA_VISA_0002.pdf"]},
    )
    rows = store.state()["transactions"]
    cards = {row["id"]: (row["card_product"], row["card_suffix"]) for row in rows}
    assert cards["visa-purchase"] == ("TARJETA_VISA", "0002")
    visa = [row["id"] for row in rows if row["id"].startswith("stmt:") and row["account"] == "Tarjeta de crédito Visa"]
    assert visa and all(cards[ident] == ("TARJETA_VISA", "0002") for ident in visa)
    fund = [row["id"] for row in rows if row["id"].startswith("stmt:") and row["account"] == "Fiducuenta"]
    assert fund and all(cards[ident] == (None, None) for ident in fund)


def test_a_statement_in_two_owners_mailboxes_stops_without_importing(store, tmp_path, preferences, monkeypatch):
    texts = {"Extracto_1_202601_TARJETA_VISA_0002.pdf": CARD}
    with pytest.raises(ValueError, match="buzones de titular1 y titular2"):
        run_reconcile(store, tmp_path, preferences, monkeypatch, texts, settings=TWO_MAILBOXES)
    assert store.state()["transactions"] == [] and store.state()["statement_checks"] == []


def test_a_statement_that_does_not_open_with_its_owners_password_is_left_out(
    store, tmp_path, preferences, monkeypatch, capsys,
):
    """A statement of Titular uno that reaches Titular dos's mailbox is never counted as theirs."""
    name = "Extracto_1_202601_TARJETA_VISA_0002.pdf"
    run_reconcile(
        store, tmp_path, preferences, monkeypatch, {name: CARD},
        settings=TWO_MAILBOXES, by_mailbox={"titular2": [name]}, opens={name: "clave-titular1"},
    )
    assert re.search("buzon titular2: .*Se probo solo la de titular2", capsys.readouterr().out)
    assert store.state()["transactions"] == [] and store.state()["statement_checks"] == []
    assert [row["field"] for row in store.state()["extraction_failures"]] == ["statement"]


def test_a_mailbox_without_its_owners_password_stops(store, tmp_path, preferences, monkeypatch):
    monkeypatch.setattr(app, "statement_settings", lambda: {
        "passwords": {"titular1": "clave-titular1"}, "approved_senders": ["banco@example.test"],
    })
    with pytest.raises(ValueError, match="Falta la contraseña de los extractos de titular2"):
        run_reconcile(
            store, tmp_path, preferences, monkeypatch, {"Extracto_1_202601_TARJETA_VISA_0002.pdf": CARD},
            settings=TWO_MAILBOXES,
            by_mailbox={"titular2": ["Extracto_1_202601_TARJETA_VISA_0002.pdf"]},
        )


def test_each_owners_proteccion_statement_is_kept_apart(store, tmp_path, preferences, monkeypatch):
    """Protección statements carry no product number; the mailbox tells whose they are."""
    texts = {"123_PensionesCesantias_202606.pdf": SEVERANCE}
    result = run_reconcile(store, tmp_path, preferences, monkeypatch, texts, settings=TWO_MAILBOXES)
    assert result["statements"] == 2
    checks = sorted((row["owner"], row["identity"]) for row in store.state()["statement_checks"])
    assert [owner for owner, _ in checks] == ["titular1", "titular2"]
    assert checks[1][1] == checks[0][1] + ":titular2"


def test_reconcile_imports_what_only_the_statements_show(store, tmp_path, preferences, monkeypatch):
    texts = {
        "Extracto_1_202601_TARJETA_MASTERCARD_0002.pdf": CARD,
        "Extracto_1_202601_FIDUCUENTA_0003.pdf": FUND,
        "Extracto_1_202601_CONSOLIDADO_0003.pdf": "no se lee",
    }
    result = run_reconcile(store, tmp_path, preferences, monkeypatch, texts)
    assert result == {"statements": 2, "matched": 0, "missing": 5, "imported": 5, "balances": 1, "reclassified": 0, "categories_proposed": 0, "duplicates": 0}
    assert {r["account"] for r in store.state()["transactions"]} == {"Tarjeta de crédito Master", "Fiducuenta"}


def test_an_unreadable_statement_is_left_out_whole_and_the_rest_are_imported(
    store, tmp_path, preferences, monkeypatch, capsys,
):
    card, credit = "Extracto_1_202601_TARJETA_MASTERCARD_0002.pdf", "Extracto_1_202602_CREDITO_4444.pdf"
    texts = {card: CARD, credit: "formato desconocido"}
    files = {credit: StatementFile(credit, credit.encode(), "2026-03-05T12:00:00+00:00")}
    store.coverage("2026-02", "partial", "x")
    result = run_reconcile(store, tmp_path, preferences, monkeypatch, texts, files=files)
    assert result["statements"] == 1 and result["imported"] > 0
    assert "CREDITO 202602 del buzon principal" in capsys.readouterr().out
    [failure] = store.state()["extraction_failures"]
    assert (failure["subject"], failure["field"], failure["day"]) == (credit, "statement", "2026-02-01")
    assert {row["product"] for row in store.state()["statement_checks"]} == {"TARJETA_MASTERCARD"}
    with pytest.raises(ValueError):  # the month cannot be closed by hand either
        store.coverage("2026-02", "reviewed", "x")
    # The queue keeps one entry per statement, not one per run.
    run_reconcile(store, tmp_path, preferences, monkeypatch, texts, files=files)
    assert len(store.state()["extraction_failures"]) == 1
    store.dismiss_failure(failure["message_id"])  # not queued again
    run_reconcile(store, tmp_path, preferences, monkeypatch, texts, files=files)
    assert store.state()["extraction_failures"] == []


def test_a_statement_that_can_be_read_now_leaves_the_queue(store, tmp_path, preferences, monkeypatch):
    name = "Extracto_1_202601_TARJETA_MASTERCARD_0002.pdf"
    damaged = StatementFile(name, None, RECEIVED, problem="El adjunto no es un archivo.")
    run_reconcile(store, tmp_path, preferences, monkeypatch, {name: CARD}, files={name: damaged})
    assert len(store.queued_failures()) == 1
    run_reconcile(store, tmp_path, preferences, monkeypatch, {name: CARD})
    assert store.queued_failures() == [] and store.state()["transactions"]


@pytest.mark.parametrize(("name", "day"), [
    ("Extracto_1_202699_TARJETA_VISA_0002.pdf", "2026-01-31"),  # not a month
    ("Extracto_1_209901_TARJETA_VISA_0002.pdf", "2026-01-31"),  # after it arrived
])
def test_an_unreadable_statement_with_an_impossible_month_goes_to_the_day_it_arrived(
    name, day, store, tmp_path, preferences, monkeypatch,
):
    run_reconcile(store, tmp_path, preferences, monkeypatch, {name: "x"})
    assert [row["day"] for row in store.state()["extraction_failures"]] == [day]


@pytest.mark.parametrize(("verified", "imported"), [
    ((False, True), {"titular2"}), ((True, False), {"titular1"}), ((False, False), set()),
])
def test_an_unverified_statement_of_another_owners_product_waits_and_never_stops_the_run(
    store, tmp_path, preferences, monkeypatch, verified, imported,
):
    boxes = {"titular1": "Extracto_1_202601_TARJETA_VISA_0002.pdf", "titular2": "Extracto_2_202601_TARJETA_VISA_0002.pdf"}
    files = {
        name: StatementFile(name, name.encode(), RECEIVED, verified=passed)
        for name, passed in zip(boxes.values(), verified)
    }

    def reconcile():
        return run_reconcile(
            store, tmp_path, preferences, monkeypatch, dict.fromkeys(boxes.values(), CARD), settings=TWO_MAILBOXES,
            by_mailbox={box: [name] for box, name in boxes.items()}, files=files,
        )

    for _ in range(2):
        assert reconcile()["statements"] == len(imported)
        state = store.state()
        assert {row["owner"] for row in state["transactions"]} == imported
        assert {check["owner"] for check in state["statement_checks"]} == imported
        queued = {item["subject"] for item in state["extraction_failures"]}
        assert queued == {name for name, passed in zip(boxes.values(), verified) if not passed}
    for failure in store.queued_failures():
        store.dismiss_failure(failure["message_id"])
    assert reconcile()["statements"] == len(imported)
    assert store.queued_failures() == []


def test_a_statement_from_an_unverified_sender_is_imported_marked_and_decides_nothing(
    store, tmp_path, preferences, monkeypatch, capsys,
):
    name = "Extracto_1_202601_TARJETA_VISA_0002.pdf"
    store.add_rule("TIENDA FICTICIA", "Compras", "personal")
    run_reconcile(
        store, tmp_path, preferences, monkeypatch, {name: CARD},
        files={name: StatementFile(name, name.encode(), RECEIVED, verified=False)},
    )
    rows = store.state()["transactions"]
    assert rows and all(row["decision"] is None and row["note"] == UNVERIFIED_NOTE for row in rows)
    assert "1 extracto(s) leidos sin verificar su remitente" in capsys.readouterr().out


def test_statements_are_read_only_when_their_settings_exist_and_half_a_setting_stops():
    assert not app.statements_configured()  # no configuration at all
    update_close(max_messages=10)
    assert not app.statements_configured()
    write_secrets({"titular1": "clave-a"})  # passwords without senders
    assert app.statements_configured()
    with pytest.raises(ValueError, match="remitentes exactos"):
        app.statement_settings()
    secrets_path().unlink()
    update_close(statement_senders=[])
    assert app.statements_configured()
    with pytest.raises(ValueError, match="remitentes exactos"):
        app.statement_settings()

def test_statement_settings_require_passwords_and_exact_senders(tmp_path):
    with pytest.raises(ValueError, match="Falta"):
        app.statement_settings()
    update_close(statement_senders=["x"])
    write_secrets({"titular1": ""})
    with pytest.raises(ValueError, match="statement_passwords") as error:
        app.statement_settings()
    assert "clave" not in str(error.value)
    update_close(statement_senders=["Banco@Example.test"])
    write_secrets({"titular1": "clave-a", "titular2": "clave-b"})
    assert app.statement_settings() == {
        "passwords": {"titular1": "clave-a", "titular2": "clave-b"}, "approved_senders": ["banco@example.test"],
    }
    update_close(statement_senders=["banco@example.test"])
    for passwords in (["clave-a"], {"otra": "clave"}, {"titular2": 7}, {"titular2": ""}):
        write_secrets(passwords)
        with pytest.raises(ValueError, match="statement_passwords"):
            app.statement_settings()
    secrets_path().unlink()
    with pytest.raises(ValueError, match="statement_passwords"):
        app.statement_settings()


def test_panel_shows_statement_checks_and_balances(store, start_panel, new_page):
    statements = [st.parse("FIDUCUENTA", "202601", FUND), st.parse("HIPOTECARIO", "202601", MORTGAGE)]
    visa = st.parse("TARJETA_VISA", "202601", CARD)
    visa.owner = "titular2"
    report = st.reconcile(statements + [visa], [], date(2026, 1, 1))
    checks = report.checks()
    for check in checks:
        if check["product"] == "HIPOTECARIO":
            check["matched"], check["missing"] = check["movements"], 0
    store.record_statements(checks, [])
    url = start_panel(store)
    page = new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(f"{url}/?month=2026-01&currency=COP&owner=titular1")
    expect(page.locator("main")).to_have_attribute("aria-busy", "false")
    blocks = page.locator("#statements-card details.statement-section")
    # Each block folds to its heading and total; one with movements no notice had opens itself.
    opened = {
        blocks.nth(index).locator("h4").inner_text(): blocks.nth(index).evaluate("node => node.open")
        for index in range(blocks.count())
    }
    assert opened == {"Inversiones": True, "Créditos": False}
    text = page.locator("#statements-card").inner_text()
    assert "Inversiones" in text and "Créditos" in text
    assert re.search(r"1[.\s]?204[.\s]?950,00", text)
    assert "Hipotecario" not in text
    # The person's choice is kept while the panel redraws.
    blocks.filter(has_text="Créditos").locator("summary").click()
    page.locator("#owner-switch").get_by_role("button", name="Hogar").click()
    page.locator("#owner-switch").get_by_role("button", name="Titular uno").click()
    text = page.locator("#statements-card").inner_text()
    assert "Hipotecario" in text
    assert "Fiducuenta *0003" in text and "Visa" not in text
    page.locator("#owner-switch").get_by_role("button", name="Titular dos").click()
    summary = page.locator("#statements-card summary").filter(has_text="Tarjetas y cuentas")
    expect(summary).to_contain_text(re.compile(r"1 extracto, (cuadra|1 con movimientos sin aviso)"))
    if not summary.evaluate("node => node.parentElement.open"):
        summary.click()
    text = page.locator("#statements-card").inner_text()
    assert "Visa *0002" in text and "Fiducuenta" not in text
    page.locator("#owner-switch").get_by_role("button", name="Hogar").click()
    card = page.locator("#statements-card")
    for block in card.locator("details.statement-section:not([open]) > summary").all():
        block.click()
    text = card.inner_text()
    assert "Tarjetas y cuentas" in text and "Inversiones" in text and "Créditos" in text
    # In the household view each statement carries its owner's tag.
    for name, owner in (("Visa *0002", "Titular dos"), ("Fiducuenta *0003", "Titular uno")):
        expect(card.locator(".statement-name").filter(has_text=name).locator(".owner-tag")).to_have_text(owner)
    assert "0/0" not in text
    assert not errors


def test_year_view_shows_how_investments_and_credits_moved(store, start_panel, new_page):
    # Month-end balances: a fund that grows, a credit that goes down, and one of Titular dos's.
    balances = [
        ("titular1", "FIDUCUENTA", "0003", "2025-12-31", 100_000_00), ("titular1", "FIDUCUENTA", "0003", "2026-02-28", 130_000_00),
        ("titular1", "CREDITO", "0004", "2026-01-31", 900_000_00), ("titular1", "CREDITO", "0004", "2026-03-31", 850_000_00),
        ("titular2", "FIDUCUENTA", "0005", "2026-02-28", 50_000_00),
        # A product with no statement in the year is left out.
        ("titular1", "CREDITO", "0006", "2025-06-30", 10_000_00),
    ]
    with store.connect() as db:
        for owner, product, suffix, end, balance in balances:
            db.execute(
                """INSERT INTO statement_checks (identity,owner,product,suffix,period_start,period_end,movements,
                matched,missing,balance_minor,checked_at) VALUES (?,?,?,?,?,?,0,0,0,?,?)""",
                (f"{owner}{product}{suffix}{end}", owner, product, suffix, end[:8] + "01", end, balance, "2026-04-01T00:00:00"),
            )
    url = start_panel(store)
    page = new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(f"{url}/?tab=year&year=2026&owner=hogar")
    expect(page.locator("main")).to_have_attribute("aria-busy", "false")
    investments, credits = page.locator("#investment-balances"), page.locator("#credit-balances")
    expect(page.locator("#balances-card")).to_be_visible()
    expect(investments.locator(".statement-head strong")).to_have_text(re.compile(r"180[.\s]?000,00"))
    expect(credits.locator(".statement-head strong")).to_have_text(re.compile(r"850[.\s]?000,00"))
    expect(credits.locator(".statement-head p")).to_contain_text(re.compile(r"bajó 50[.\s]?000,00"))
    assert "*0006" not in credits.inner_text()
    # Each group has its own colour, apart from income blue and spending orange.
    colours = page.evaluate("""() => {
      const style = getComputedStyle(document.documentElement);
      const line = id => document.querySelector(`${id} svg.balance-chart polyline`);
      return [line('#investment-balances').getAttribute('stroke'), line('#credit-balances').getAttribute('stroke'),
              style.getPropertyValue('--s3').trim(), style.getPropertyValue('--s7').trim()];
    }""")
    assert colours[0] == colours[2] and colours[1] == colours[3]
    # Changes wear the year table's colours: investments up and debt down are good.
    expect(investments.locator(".statement-head .balance-change")).to_have_class(re.compile(r"\bpositive\b"))
    expect(credits.locator(".statement-head .balance-change")).to_have_class(re.compile(r"\bpositive\b"))
    # Only totals by default: the products are folded.
    products = investments.locator("details.balance-products")
    expect(products.locator("summary")).to_have_text("2 productos")
    expect(products).not_to_have_attribute("open", "")
    products.locator("summary").click()
    fund = investments.locator(".statement-row").filter(has_text="*0003")
    expect(fund).to_contain_text(re.compile(r"Subió 30[.\s]?000,00\sCOP en el año · al 28 feb 2026"))
    late = investments.locator(".statement-row").filter(has_text="*0005")
    expect(late).to_contain_text("desde el 28 feb 2026")

    def tips():
        return investments.locator("svg.balance-chart rect[data-tip]").evaluate_all("rects => rects.map(rect => rect.dataset.tip)")

    # The total: one point per month up to now, repeating the last balance. The month a
    # product starts to count is marked, so its arrival does not read as money coming in.
    total = tips()
    assert re.search(r"Enero de 2026: 100[.\s]?000,00", total[0])
    assert re.search(r"Febrero de 2026: 180[.\s]?000,00\sCOP · 2 productos · empieza a contar Fiducuenta \*0005", total[1])
    expect(late.locator(".balance-note")).to_have_text("Se suma al total desde febrero de 2026; ese salto no es dinero que entró.")
    expect(fund.locator(".balance-note")).to_have_count(0)
    # Choosing a product shows only its balance; choosing it again, or "Ver total", goes back.
    fund.click()
    expect(fund).to_have_attribute("aria-pressed", "true")
    expect(investments.locator(".balance-focus")).to_contain_text("Mostrando Fiducuenta *0003")
    # The other product's note stays in the list while one product is shown.
    expect(late.locator(".balance-note")).to_have_count(1)
    assert re.search(r"Marzo de 2026: 130[.\s]?000,00\sCOP( · toca para ver el mes)?$", tips()[2])
    investments.get_by_role("button", name="Ver total").click()
    expect(fund).to_have_attribute("aria-pressed", "false")
    assert tips() == total
    # Folding the products while one is shown goes back to the total.
    fund.click()
    investments.locator("details.balance-products > summary").click()
    expect(investments.locator("details.balance-products")).not_to_have_attribute("open", "")
    expect(investments.locator(".balance-focus")).to_have_count(0)
    assert tips() == total
    investments.locator("details.balance-products > summary").click()
    # Titular dos has no credits: their investments are centred instead of leaving an empty column.
    page.locator("#owner-switch").get_by_role("button", name="Titular dos").click()
    expect(credits).to_be_hidden()
    expect(page.locator(".balance-grid")).to_have_class(re.compile(r"\bsingle\b"))
    card, chart = page.locator("#balances-card").bounding_box(), investments.bounding_box()
    assert abs((chart["x"] - card["x"]) - (card["x"] + card["width"] - chart["x"] - chart["width"])) < 4
    page.locator("#owner-switch").get_by_role("button", name="Titular uno").click()
    expect(page.locator(".balance-grid")).not_to_have_class(re.compile(r"\bsingle\b"))
    assert "*0005" not in investments.inner_text()
    assert not errors


def test_payroll_deducted_instalment_adds_matching_payroll_income(store):
    credit = st.parse("CREDITO", "202602", CREDIT)
    report = st.reconcile([credit], [], date(2026, 1, 1))
    store.record_statements(report.checks(), [st.missing_event(c, "Otros gastos", "Otros ingresos") for c in report.missing])
    loan = store.state()["transactions"][0]
    assert store.set_payroll_deduction("titular1", "4444") == 0  # pending instalment: nothing yet
    store.decide(loan["id"], "family")
    twins = [r for r in store.state()["transactions"] if r["id"].startswith("payroll:")]
    assert [(t["decision"], t["category"], t["amount_minor"], t["day"]) for t in twins] == [
        ("income", "Nómina", loan["amount_minor"], loan["day"]),
    ]
    assert "balance 0.00" in store.summary("2026-02")  # the deduction no longer counts twice
    store.decide(loan["id"], "family")  # deciding again does not duplicate it
    assert sum(r["id"].startswith("payroll:") for r in store.state()["transactions"]) == 1
    store.decide(loan["id"], "exclude")
    assert not any(r["id"].startswith("payroll:") for r in store.state()["transactions"])
    with store.connect() as db:
        actions = [row[0] for row in db.execute("SELECT value FROM audit WHERE action='payroll-deduction-income'")]
    assert actions == ["added", "removed"]
    with pytest.raises(ValueError):
        store.set_payroll_deduction("titular1", "44a4")


def test_payroll_deduction_applies_to_already_decided_instalments(store):
    credit = st.parse("CREDITO", "202602", CREDIT)
    report = st.reconcile([credit], [], date(2026, 1, 1))
    store.record_statements(report.checks(), [st.missing_event(c, "Otros gastos", "Otros ingresos") for c in report.missing])
    store.decide(store.state()["transactions"][0]["id"], "personal")
    assert store.set_payroll_deduction("titular1", "4444") == 1
    assert store.set_payroll_deduction("titular1", "4444") == 0


def test_only_the_ordinary_instalment_counts_as_payroll_and_the_extra_waits(store):
    january = st.parse("CREDITO", "202601", CREDIT.replace("2/05/2026", "1/05/2026").replace(
        "TOTAL 450,000.00 451,000.00", "TOTAL 400,000.00 400,000.00"))
    june = st.parse("CREDITO", "202602", CREDIT.replace(
        "TOTAL 450,000.00 451,000.00", "TOTAL 1,900,000.00 400,000.00"))
    report = st.reconcile([january, june], [], date(2026, 1, 1))
    store.record_statements(report.checks(), [st.missing_event(c, "Otros gastos", "Otros ingresos") for c in report.missing])
    store.set_payroll_deduction("titular1", "4444")
    loans = sorted((r for r in store.state()["transactions"] if r["kind"] == "loan"), key=lambda r: r["day"])
    for loan in loans:
        store.decide(loan["id"], "family")
    rows = {r["id"]: r for r in store.state()["transactions"]}
    big = loans[1]
    assert (rows["payroll:" + big["id"]]["amount_minor"], rows["payroll:" + big["id"]]["decision"]) == (40000000, "income")
    extra = rows["payroll-extra:" + big["id"]]
    assert (extra["amount_minor"], extra["decision"], extra["kind"]) == (150000000, None, "income")
    assert "payroll-extra:" + loans[0]["id"] not in rows  # paid exactly the instalment
    store.decide(extra["id"], "exclude")  # it was paid from an account
    store.decide(big["id"], "family")  # syncing again keeps the person's choice
    assert {r["id"]: r for r in store.state()["transactions"]}[extra["id"]]["decision"] == "exclude"
    store.decide(big["id"], "exclude")
    assert not any(r["id"].endswith(big["id"]) and r["id"] != big["id"] for r in store.state()["transactions"])


@pytest.mark.parametrize("owner", ["titular1", "titular2"])
def test_payroll_uses_only_the_credits_owners_statement_due(store, owner):
    own = replace(st.parse("CREDITO", "202602", CREDIT), owner=owner)
    report = st.reconcile([own], [], date(2026, 1, 1))
    store.record_statements(report.checks(), [st.missing_event(c, "Otros gastos", "Otros ingresos") for c in report.missing])
    other = replace(
        st.parse("CREDITO", "202601", CREDIT.replace("2/05/2026", "1/05/2026")),
        owner="titular2" if owner == "titular1" else "titular1", due_minor=100, movements=[],
    )
    store.record_statements(st.Reconciliation([other], [], []).checks(), [])
    loan = next(r for r in store.state()["transactions"] if r["kind"] == "loan")
    store.set_payroll_deduction(owner, "4444")
    store.decide(loan["id"], "family")
    rows = {r["id"]: r for r in store.state()["transactions"]}
    assert rows["payroll:" + loan["id"]]["amount_minor"] == loan["amount_minor"]
    assert rows["payroll:" + loan["id"]]["owner"] == owner
    assert "payroll-extra:" + loan["id"] not in rows


# ---------------------------------------------------------------- Protección (fictitious text)


VOLUNTARY_CURRENT = """Hola Persona Ficticia
Esto pasó en el último período de tu Fondo de Pensiones Voluntarias.
Datos personales
Persona Ficticia
CC 0000000000
persona@example.test
Datos del extracto
Período: 30 de Septiembre 2026 a
31 de Octubre 2026
Fecha expedición: Noviembre 8 de 2026
Saldo que tenías a corte del 30 de Septiembre 2026 Saldo inicial del período:$ 10,000,000
Aportes
El dinero que ingresó a tu cuenta. +$ 500,000
Retiros
Dinero que sacaste de tu cuenta. -$ 0
Traslados a otras entidades
Movimientos que realizaste hacia otras entidades. -$ 0
Rendimiento neto
Corresponde al rendimiento de tu inversión después de descontar el
costo de administración del mes (0.10%).
-$ 200,003
Devolución de costo administración
Tu beneficio por mantener una inversión constante con Protección. +$ 20,000
Saldo a corte 31 de Octubre 2026
Saldo final del período
$ 10,320,000
Aportes $ 500,000
"""
VOLUNTARY_PREVIOUS = """Llevas 30 meses con este fondo
En este tiempo has invertido $ 9,000,000
Rendimiento bruto $ 950,000
Rendimiento neto $ 900,000
1. Resumen de tu cuenta y período
Resumen de tu cuenta
Resumen de este período
Saldo inicial
Diciembre 31 de 2025
$ 10,000,000
Enero 31 de 2026
Saldo final
$ 11,320,000
Fecha afiliación
2020/01/01 Tu período
Aportes
$ 400,000
Retiros Gastos y comisiones
$ 0 -$ 50,000
Datos del extracto
Período: Diciembre 31 de 2025  a  Enero 31 de 2026
Traslados de recursos de/hacia fondos de pensiones  $ 0
Aportes  $ 0
Retiros  $ 0
Rendimientos  $ 0
Aportes $ 400,000
Rendimientos $ 900,000
Devolución de comisión $ 20,000
Gastos y comisiones -$ 50,000
"""
SEVERANCE = """EXTRACTO FONDO DE CESANTÍAS PROTECCIÓN
Saldo del periodo comprendido entre: 2026/04/01 a 2026/09/30
Saldo Inicial
Aportes
Retiro
Valorización
Saldo Final
$ 20.000.000 $ 1.000.000 $ 0 $ -99.999 $ 20.900.001
"""

# The real layout: lifetime summary (obligatory, voluntary, returns, bond, total), the
# period on two lines next to the statement number, and the quarter's labelled figures.
OBLIGATORY = """Extracto de Pensión Obligatoria
Mis aportes obligatorios Mis aportes voluntarios Netos Mis rendimientos Mi saldo total ahorrado
Aportes Obligatorios Aportes Voluntarios
$ 40.000.000  $ 0  $ 10.000.000  $ 0  $ 50.000.000
Período del
extracto
Julio 01 de 2026
Septiembre 30 de 2026 PO123456789 Octubre 15 de 2026
Aportes totales en mi cuenta de ahorro individual $ 40.000.000
Mis rendimientos totales en mi cuenta de ahorro individual $ 10.000.000
Aportes obligatorios abonados a mi cuenta de ahorro individual en el trimestre $ 1.500.000
Mis rendimientos del trimestre $ 500.000
Mis aportes voluntarios netos del trimestre $ 0
Comisión de administración de mis aportes voluntarios del trimestre $ 0
"""


def test_protection_attachment_names_and_statement_mails_are_recognised():
    assert st.identify("0A81F6F5012E_PensionVoluntaria_202610.pdf") == ("PROTECCION_VOLUNTARIA", "202610")
    assert st.identify("0A81F716DA_PensionesCesantias_202609.pdf") == ("PROTECCION_CESANTIAS", "202609")
    assert st.identify("0A81F6F5BA_PensionesObligatorias_202610.pdf") == ("PROTECCION_OBLIGATORIA", "202610")
    assert st.identify("Extracto_1_202601_FIDUCUENTA_0003.pdf") == ("FIDUCUENTA", "202601")
    assert st.identify("PensionVoluntaria_202610.pdf") is None and st.identify("otro.pdf") is None
    assert all(st.STATEMENT_NAME.fullmatch(name) for name in (
        "0A81F6F5012E_PensionVoluntaria_202610.pdf", "Extracto_1_202601_FIDUCUENTA_0003.pdf",
        "0A81F6F5BA_PensionesObligatorias_202610.pdf",
    ))
    for subject in (
        "Extracto Pensiones Voluntarias Protección S.A.", "Extracto Pensiones Voluntarias Proteccion S.A",
        "Extracto de Cesantias Protección.", "Extracto de Pensiones Obligatorias Protección S.A",
    ):
        assert st.is_statement_notice("AFP_Proteccion@proteccion.com", subject)
    assert not st.is_statement_notice("afp_proteccion@proteccion.com", "Recibimos tu aporte")
    assert not st.is_statement_notice("otro@example.test", "Extracto Pensiones Voluntarias Protección S.A.")


def test_current_voluntary_statement_keeps_balance_and_period_figures():
    statement = st.parse("PROTECCION_VOLUNTARIA", "202610", VOLUNTARY_CURRENT)
    assert (statement.product, statement.suffix) == ("PROTECCION_VOLUNTARIA", "")
    assert (statement.period_start, statement.period_end) == (date(2026, 9, 30), date(2026, 10, 31))
    # Printed figures are rounded to whole pesos; the stored returns absorb the gap.
    assert (statement.opening_minor, statement.contributions_minor, statement.withdrawals_minor) == (
        1_000_000_000, 50_000_000, 0,
    )
    assert (statement.returns_minor, statement.balance_minor) == (-18_000_000, 1_032_000_000)
    assert statement.movements == []  # figures only: nothing to import


def test_previous_voluntary_format_reads_the_labelled_detail_not_the_empty_template():
    statement = st.parse("PROTECCION_VOLUNTARIA", "202601", VOLUNTARY_PREVIOUS)
    assert (statement.period_start, statement.period_end) == (date(2025, 12, 31), date(2026, 1, 31))
    assert (
        statement.opening_minor, statement.contributions_minor, statement.withdrawals_minor,
        statement.returns_minor, statement.balance_minor,
    ) == (1_000_000_000, 40_000_000, 0, 92_000_000, 1_132_000_000)


def test_severance_statement_reads_its_summary_including_a_negative_valuation():
    statement = st.parse("PROTECCION_CESANTIAS", "202609", SEVERANCE)
    assert (statement.period_start, statement.period_end) == (date(2026, 4, 1), date(2026, 9, 30))
    assert (
        statement.opening_minor, statement.contributions_minor, statement.withdrawals_minor,
        statement.returns_minor, statement.balance_minor,
    ) == (2_000_000_000, 100_000_000, 0, -9_999_900, 2_090_000_100)


def test_obligatory_statement_deduces_its_opening_from_the_quarter():
    statement = st.parse("PROTECCION_OBLIGATORIA", "202610", OBLIGATORY)
    assert (statement.product, statement.suffix) == ("PROTECCION_OBLIGATORIA", "")
    assert (statement.period_start, statement.period_end) == (date(2026, 7, 1), date(2026, 9, 30))
    assert (
        statement.opening_minor, statement.contributions_minor, statement.withdrawals_minor,
        statement.returns_minor, statement.balance_minor,
    ) == (4_800_000_000, 150_000_000, 0, 50_000_000, 5_000_000_000)
    assert statement.movements == []


@pytest.mark.parametrize("product,text,old,new", [
    ("PROTECCION_VOLUNTARIA", VOLUNTARY_CURRENT, "$ 10,320,000\nAportes", "$ 10,320,011\nAportes"),
    ("PROTECCION_VOLUNTARIA", VOLUNTARY_PREVIOUS, "Saldo final\n$ 11,320,000", "Saldo final\n$ 11,321,000"),
    ("PROTECCION_CESANTIAS", SEVERANCE, "$ 20.900.001", "$ 20.900.050"),
    ("PROTECCION_OBLIGATORIA", OBLIGATORY, "$ 0  $ 50.000.000", "$ 0  $ 50.000.100"),
    ("PROTECCION_OBLIGATORIA", OBLIGATORY, "individual $ 10.000.000", "individual $ 10.000.001"),
])
def test_protection_figures_that_do_not_add_up_beyond_rounding_are_refused(product, text, old, new):
    assert old in text
    with pytest.raises(st.StatementError, match="no cuadra"):
        st.parse(product, "202610", text.replace(old, new))


@pytest.mark.parametrize("product,text,missing", [
    ("PROTECCION_VOLUNTARIA", VOLUNTARY_CURRENT, "Saldo final del período\n"),
    ("PROTECCION_VOLUNTARIA", VOLUNTARY_PREVIOUS, "Rendimiento neto $ 900,000\n"),
    ("PROTECCION_VOLUNTARIA", VOLUNTARY_CURRENT, "Período: 30 de Septiembre 2026 a\n"),
    ("PROTECCION_CESANTIAS", SEVERANCE, "Saldo del periodo comprendido entre: 2026/04/01 a 2026/09/30\n"),
    ("PROTECCION_OBLIGATORIA", OBLIGATORY, "Mis rendimientos del trimestre $ 500.000\n"),
    ("PROTECCION_OBLIGATORIA", OBLIGATORY, "Septiembre 30 de 2026 PO123456789 Octubre 15 de 2026\n"),
    ("PROTECCION_OBLIGATORIA", OBLIGATORY, "$ 40.000.000  $ 0  $ 10.000.000  $ 0  $ 50.000.000\n"),
])
def test_incomplete_protection_statements_are_refused(product, text, missing):
    assert missing in text
    with pytest.raises(st.StatementError):
        st.parse(product, "202610", text.replace(missing, ""))


def test_reconcile_stores_protection_figures_without_importing_movements(store, tmp_path, preferences, monkeypatch):
    texts = {
        "0A81F6F5_PensionVoluntaria_202610.pdf": VOLUNTARY_CURRENT,
        "0A81F716_PensionesCesantias_202609.pdf": SEVERANCE,
        "0A81F6BA_PensionesObligatorias_202610.pdf": OBLIGATORY,
        "0A81F6F5_PensionVoluntaria_202512.pdf": VOLUNTARY_PREVIOUS,  # before the start: skipped
    }
    result = run_reconcile(store, tmp_path, preferences, monkeypatch, texts)
    assert result == {"statements": 3, "matched": 0, "missing": 0, "imported": 0, "balances": 3, "reclassified": 0, "categories_proposed": 0, "duplicates": 0}
    assert store.state()["transactions"] == []
    checks = {check["product"]: check for check in store.state()["statement_checks"]}
    assert checks["PROTECCION_VOLUNTARIA"]["contributions_minor"] == 50_000_000
    assert checks["PROTECCION_VOLUNTARIA"]["returns_minor"] == -18_000_000
    assert checks["PROTECCION_CESANTIAS"]["balance_minor"] == 2_090_000_100
    obligatory = checks["PROTECCION_OBLIGATORIA"]
    assert (obligatory["opening_minor"], obligatory["returns_minor"]) == (4_800_000_000, 50_000_000)
    # Repeating it changes nothing.
    run_reconcile(store, tmp_path, preferences, monkeypatch, texts)
    assert len(store.state()["statement_checks"]) == 3


def test_a_protection_statement_mail_is_never_sent_to_ollama(preferences):

    class NoModel:
        def complete_json(self, system, user):
            raise AssertionError("A statement e-mail must not reach Ollama.")

    own = replace(preferences, approved_senders=["afp_proteccion@proteccion.com"])
    mail = Mail(
        "id", "afp_proteccion@proteccion.com", "Extracto Pensiones Voluntarias Protección S.A.",
        "2026-03-05T23:00:51+00:00", "Adjuntamos tu extracto. Saldo $ 1.234.567",
    )
    assert extract(mail, own, NoModel()) == []


# ---------------------------------------------------------------- prepaid card top-ups


SAVINGS_TOPUP = """Extracto de cuenta
DESDE: 2026/01/01 HASTA: 2026/03/31
CUENTA DE AHORROS
CALLE FICTICIA 1 # 2-3 NÚMERO 12345670001
SALDO ANTERIOR $ 1,000,000.00 SALDO PROMEDIO $ 950,000
TOTAL ABONOS $ .00 CUENTAS X COBRAR $ .00
TOTAL CARGOS $ 86,860.00 VALOR INTERESES PAGADOS $ .00
SALDO ACTUAL $ 913,140.00 RETEFUENTE $ .00
FECHA DESCRIPCIÓN SUCURSAL DCTO. VALOR SALDO
23/01 RECARGA DE TARJETA CIVICA -18,430.00 981,570.00
24/01 RECARGA DE TARJETA CIVICA -18,430.00 963,140.00
25/01 PAGO SUC VIRT TC MASTER DOLAR -50,000.00 913,140.00
"""


@pytest.mark.parametrize("description,hint", [
    ("RECARGA DE TARJETA CIVICA", "purchase"),
    ("Recarga Tarjeta Civica", "purchase"),
    ("PAGO SUC VIRT TC MASTER DOLAR", "card_payment"),
    ("ABONO SUCURSAL VIRTUAL TARJETA", "card_payment"),
])
def test_a_prepaid_card_top_up_is_a_purchase_not_a_credit_card_payment(description, hint):
    assert st._hint(description, outflow=True) == hint


def test_reconcile_corrects_pending_movements_it_imported_with_an_old_kind(store, tmp_path, preferences, monkeypatch):
    savings = st.parse("CTA_AHORROS", "202601", SAVINGS_TOPUP)
    report = st.reconcile([savings], [], date(2026, 1, 1))
    events = [st.missing_event(c, "Otros gastos", "Otros ingresos") for c in report.missing]
    assert [event["kind"] for event in events] == ["purchase", "purchase", "card_payment"]
    # As the previous reader stored them: both top-ups as card payments, one already decided.
    store.record_statements(report.checks(), [
        {**event, "kind": "card_payment"} if "CIVICA" in event["merchant"] else event for event in events
    ])
    decided = events[1]["id"]
    store.decide(decided, "exclude")

    texts = {"Extracto_1_202601_CTA_AHORROS_0001.pdf": SAVINGS_TOPUP}
    result = run_reconcile(store, tmp_path, preferences, monkeypatch, texts)
    assert (result["imported"], result["reclassified"]) == (0, 1)

    kinds = {row["id"]: (row["kind"], row["decision"]) for row in store.state()["transactions"]}
    assert kinds[events[0]["id"]] == ("purchase", None)
    assert kinds[decided] == ("card_payment", "exclude")  # a person's decision stands
    # «PAGO SUC VIRT TC …» from savings is a fixed own-card payment: No cuenta.
    assert kinds[events[2]["id"]] == ("card_payment", "exclude")
    with store.connect() as db:
        audit = db.execute("SELECT target, value FROM audit WHERE action='statement-reclassify'").fetchall()
    assert [tuple(row) for row in audit] == [(events[0]["id"], "card_payment -> purchase")]
    # Repeating it changes nothing.
    assert run_reconcile(store, tmp_path, preferences, monkeypatch, texts)["reclassified"] == 0


def test_own_card_payment_wording_is_decided_not_counted_only_on_card_statements(store):
    def line(event_id, merchant, account, owner="titular1", kind="card_payment"):
        return statement_line(event_id, merchant, account=account, owner=owner, kind=kind, amount_minor=5000000)
    store.record_statements([], [
        line("amex", "ABONO SUCURSAL VIRTUAL", "Tarjeta de crédito Amex"),
        line("visa", "Abono  sucursal-virtual", "Tarjeta de crédito Visa", owner="titular2"),
        line("savings", "ABONO SUCURSAL VIRTUAL", "Cuenta de ahorros"),
        line("other", "ABONO SUCURSAL VIRTUAL REF 123", "Tarjeta de crédito Master"),
        line("buy", "ABONO SUCURSAL VIRTUAL", "Tarjeta de crédito Master", kind="purchase"),
    ])

    rows = {row["id"]: row for row in store.state()["transactions"]}
    assert rows["stmt:amex"]["decision"] == rows["stmt:visa"]["decision"] == "exclude"
    assert "pago propio" in rows["stmt:amex"]["reason"]
    assert all(rows[f"stmt:{key}"]["decision"] is None for key in ("savings", "other", "buy"))
    with store.connect() as db:
        audit = db.execute("SELECT target,value FROM audit WHERE action='decision-statement-phrase'").fetchall()
    assert sorted(map(tuple, audit)) == [("stmt:amex", "exclude: ABONO SUCURSAL VIRTUAL"), ("stmt:visa", "exclude: ABONO SUCURSAL VIRTUAL")]
    assert "COP: personal 0.00;" in store.summary("2026-01")

    # A person's later change stands: recording statements again does not decide it back.
    store.decide("stmt:amex", "third_party_payment")
    store.record_statements([], [])
    assert {row["id"]: row["decision"] for row in store.state()["transactions"]}["stmt:amex"] == "third_party_payment"


def test_statement_purchases_arrive_with_a_proposed_category_but_pending(store):
    store.add_rule("PEAJE", "Transporte", "family")
    store.import_message("old", [{
        "id": "old", "message_id": "old", "day": "2026-01-02", "merchant": "TIENDA LUNA",
        "account": "Tarjeta A", "amount_minor": 100, "currency": "COP", "category": "Compras",
        "kind": "purchase", "decision": None, "reason": "aviso",
    }])
    store.decide("old", "personal", "Salud y farmacia")

    def line(event_id, merchant, kind="purchase"):
        return statement_line(event_id, merchant, kind=kind, amount_minor=100)

    class Down:
        def suggest_categories(self, merchants, categories, examples=None):
            raise LocalModelError("Ollama apagado")

    events = [line("a", "FLYPASS PEAJE"), line("b", "TIENDA LUNA"), line("c", "COMERCIO RARO"), line("d", "TIENDA LUNA", "transfer")]
    proposals, failed = propose_purchase_categories(
        CategoryHistory.from_store(store, store.preferences().categories), store.preferences().categories, Down(), events,
    )
    assert failed and proposals == {
        "stmt:a": {"category": "Transporte", "source": "rule"},
        "stmt:b": {"category": "Salud y farmacia", "source": "history"},
    }
    assert [event["category"] for event in events] == ["Transporte", "Salud y farmacia", "Otros gastos", "Otros gastos"]
    assert "una de tus reglas" in events[0]["reason"] and "decisiones anteriores" in events[1]["reason"]
    store.record_statements([], events)
    store.save_category_suggestions(proposals, replace=False)
    state = store.state()
    decided = {row["id"]: (row["decision"], row["category"]) for row in state["transactions"]}
    # The rule now decides its statement purchase; the rest stay pending with a proposal.
    assert decided["stmt:a"] == ("family", "Transporte") and decided["stmt:b"] == (None, "Salud y farmacia")
    # Kept for the panel, only while the movement is pending.
    assert "stmt:a" not in state["category_suggestions"]
    assert state["category_suggestions"]["stmt:b"] == {"category": "Salud y farmacia", "source": "history"}
    with pytest.raises(ValueError):
        store.save_category_suggestions({"stmt:b": {"category": "Inventada", "source": "ollama"}}, replace=True)
    assert store.state()["category_suggestions"] == {"stmt:b": {"category": "Salud y farmacia", "source": "history"}}


def test_savings_interest_and_own_card_payments_are_decided_by_their_fixed_wording(store):
    def line(event_id, merchant, account, kind):
        category = "Otros ingresos" if kind == "income" else "Otros gastos"
        return statement_line(event_id, merchant, account=account, kind=kind, category=category, owner="titular2")
    store.record_statements([], [
        line("interest", "ABONO INTERESES AHORROS", "Cuenta de ahorros", "income"),
        line("master", "PAGO SUC VIRT TC MASTER DOLAR", "Cuenta de ahorros", "card_payment"),
        line("visa", "PAGO SUC VIRT TC VISA", "Cuenta de ahorros", "card_payment"),
        line("auto", "PAGO AUTOM TC MASTER DOLAR", "Cuenta de ahorros", "card_payment"),
        line("elsewhere", "ABONO INTERESES AHORROS", "Fiducuenta", "income"),
        line("other", "PAGO SUC VIRT TC OTRA", "Cuenta de ahorros", "card_payment"),
    ])
    rows = {row["id"]: row for row in store.state()["transactions"]}
    assert (rows["stmt:interest"]["decision"], rows["stmt:interest"]["category"]) == ("income", "Otros ingresos")
    assert rows["stmt:master"]["decision"] == rows["stmt:visa"]["decision"] == "exclude"
    assert all(rows[f"stmt:{key}"]["decision"] is None for key in ("auto", "elsewhere", "other"))
    assert "intereses" in rows["stmt:interest"]["reason"]


def test_rules_never_decide_a_statement_line_marked_as_possible_duplicate(store):
    store.record_statements([], [{
        "id": "stmt:dup", "message_id": "statement:x", "day": "2026-01-10", "merchant": "TIENDA DOBLE",
        "account": "Tarjeta de crédito Visa", "amount_minor": 1000, "currency": "COP",
        "category": "Otros gastos", "kind": "purchase", "decision": None, "owner": "titular1",
        "reason": "Leído del extracto.",
    }])
    with store.connect() as db:
        db.execute("UPDATE transactions SET note=? WHERE id='stmt:dup'", (DUPLICATE_NOTE + " de prueba",))
    store.add_rule("TIENDA DOBLE", "Compras", "personal")
    assert store.state()["transactions"][0]["decision"] is None


def test_a_fund_addition_never_matches_a_withdrawal_of_the_same_value_and_day():
    """Both happened on one day; matching only by value left two withdrawals and no addition."""
    day = date(2026, 5, 26)
    fund = st.Statement("FIDUCUENTA", "3del", date(2026, 5, 1), date(2026, 5, 31), [
        st.Movement(day, "ADICION", 100, "COP", "investment"),
        st.Movement(day, "RETIRO TRASLA", -100, "COP", "investment_withdrawal"),
    ])
    base = {"owner": "titular1", "day": "2026-05-26", "amount_minor": 100, "currency": "COP", "kind": "unknown"}
    notice = {**base, "id": "out", "merchant": "Retiraste $1.00", "decision": "investment_withdrawal"}
    candidates = st.pair_internal([fund])
    matched, missing = st.match_existing(candidates, [notice])
    assert [(c.movement.description, row) for c, row in matched] == [("RETIRO TRASLA", "out")]
    assert [c.movement.description for c in missing] == ["ADICION"]
    added = {**base, "id": "in", "merchant": "Fondo", "kind": "investment", "decision": "investment"}
    matched, missing = st.match_existing(candidates, [added, notice])
    assert {c.movement.description: row for c, row in matched} == {"ADICION": "in", "RETIRO TRASLA": "out"}
    assert missing == []
    # The model called this withdrawal an investment; the person's decision says what it is.
    mistyped = {**notice, "kind": "investment"}
    matched, _missing = st.match_existing(candidates, [mistyped])
    assert [(c.movement.description, row) for c, row in matched] == [("RETIRO TRASLA", "out")]


def test_equal_lines_of_one_statement_are_different_movements_but_not_across_statements():
    def statement(end, *movements):
        return st.Statement("CTA_AHORROS", "0001", date(2026, 5, 1), end, list(movements))

    top_up = st.Movement(date(2026, 5, 27), "RECARGA", 100, "COP", "purchase")
    first = statement(date(2026, 5, 31), top_up, top_up)
    candidates = st.pair_internal([first, statement(date(2026, 6, 30), top_up)])
    assert len(candidates) == 2 and len({st.line_id(c) for c in candidates}) == 2
    # The first one keeps the id it had before equal lines were told apart.
    assert st.line_id(candidates[0]) == st.line_id(st.Candidate(first, top_up))
    # Each takes its own notice; with one notice, the other is imported.
    row = {"id": "a", "owner": "titular1", "day": "2026-05-27", "amount_minor": 100, "currency": "COP",
           "kind": "purchase", "merchant": "RECARGA", "decision": "personal"}
    matched, missing = st.match_existing(candidates, [row])
    assert (len(matched), len(missing)) == (1, 1)
    # Running it again finds both and imports nothing.
    imported = {**row, "id": st.line_id(missing[0])}
    assert st.match_existing(candidates, [row, imported])[1] == []
    # An equal line of the next day keeps its own row.
    next_day = st.Candidate(first, st.Movement(date(2026, 5, 28), "RECARGA", 100, "COP", "purchase"))
    later = {**row, "id": st.line_id(next_day), "day": "2026-05-28"}
    matched, missing = st.match_existing([*candidates, next_day], [row, later])
    assert (next_day, later["id"]) in [(c, i) for c, i in matched] and missing == [candidates[1]]


def test_money_entering_savings_never_matches_money_leaving_it():
    day = date(2026, 9, 23)
    savings = st.Statement("CTA_AHORROS", "0001", date(2026, 9, 1), date(2026, 9, 30), [
        st.Movement(day, "CONSIGNACION", -100, "COP", "income"),
        st.Movement(day, "TRANSF A ALGUIEN", 100, "COP", "transfer"),
        st.Movement(day, "TRASLADO", 300, "COP", "unknown"),
    ])
    base = {"owner": "titular1", "day": "2026-09-23", "currency": "COP", "merchant": "X"}
    spent = {**base, "id": "spent", "amount_minor": 100, "kind": "transfer", "decision": "personal"}
    received = {**base, "id": "received", "amount_minor": 100, "kind": "income", "decision": None}
    unsure = {**base, "id": "unsure", "amount_minor": 300, "kind": "unknown", "decision": None}
    candidates = [c for c in (st.Candidate(savings, m) for m in savings.movements)]
    matched, missing = st.match_existing(candidates, [spent, received, unsure])
    assert {c.movement.description: row for c, row in matched} == {
        "CONSIGNACION": "received", "TRANSF A ALGUIEN": "spent", "TRASLADO": "unsure",
    }
    assert missing == []
    pending = {**spent, "id": "pending", "decision": None}
    matched, missing = st.match_existing(candidates, [pending, received, unsure])
    assert dict((c.movement.description, row) for c, row in matched)["CONSIGNACION"] == "received" and missing == []
    matched, missing = st.match_existing(candidates, [spent, unsure])
    assert [c.movement.description for c in missing] == ["CONSIGNACION"]


def test_a_statement_that_breaks_the_reader_stops_with_a_statement_error(monkeypatch):
    def broken(stream):
        raise KeyError("/Root")

    monkeypatch.setattr(st, "PdfReader", broken)
    with pytest.raises(st.StatementError, match="ilegible"):
        st.decrypt_text(b"%PDF-1.4", "clave")


# ---------------------------------------------------------------- every unreadable statement stops


def test_amounts_and_hints_of_statement_lines():
    assert st._us_amount("-. 25") == -25 and st._us_amount(". 25") == 25
    with pytest.raises(st.StatementError, match="Importe no reconocido"):
        st._us_amount("doce")
    assert st._hint("TRASLADO DE FONDO FICTICIO", False) == "investment_withdrawal"
    assert st._hint("PAGO CREDITO HIPOTECARIO", True) == "loan"
    assert st._hint("TRANSFERENCIA A PERSONA", True) == "transfer"
    assert st._hint("COMPRA EN TIENDA", True) == "unknown"


@pytest.mark.parametrize("product,period,text,error", [
    ("CTA_AHORROS", "202601", SAVINGS.replace("DESDE: 2026/01/01 HASTA: 2026/03/31\n", ""), "sin periodo"),
    ("TARJETA_VISA", "202601", CARD.replace("TARJETA: ************0002\n", ""), "sin número de tarjeta"),
    ("TARJETA_VISA", "202601", CARD.replace("Moneda de cuenta en: PESOS\n", ""), "sin sección de moneda"),
    ("TARJETA_VISA", "202601", "TARJETA: ************0002\nSin datos\n", "no reconocido"),
    ("FIDUCUENTA", "202601", FUND.replace("DESDE: 20260101 HASTA: 20260131\n", ""), "sin periodo"),
    ("FIDUCUENTA", "202601", FUND.replace("5.000,00 50,00 1.204.950,00 12,00000000\n", ""), "sin nuevo saldo"),
    ("HIPOTECARIO", "202601", MORTGAGE.replace("11122233344\n", ""), "formato no reconocido"),
    ("OTRO", "202601", "", "no soportado"),
])
def test_a_statement_missing_its_identity_or_figures_stops(product, period, text, error):
    with pytest.raises(st.StatementError, match=error):
        st.parse(product, period, text)


def test_a_fund_withdrawal_and_a_credit_with_nothing_paid_are_read():
    fund = st.parse("FIDUCUENTA", "202601", FUND + "20260120 RETIRO 100.000,00 1,00000000 1.100.000,00\n")
    assert [(m.hint, m.amount_minor) for m in fund.movements][-1] == ("investment_withdrawal", -10_000_000)
    credit = st.parse("CREDITO", "202601", CREDIT.replace("TOTAL 450,000.00", "TOTAL 0.00"))
    assert credit.movements == [] and credit.paid_minor == 0


def test_a_statement_too_large_to_be_a_pdf_statement_stops():
    with pytest.raises(st.StatementError, match="demasiado grande"):
        st.decrypt_text(b"x" * (st.MAX_PDF_BYTES + 1), "clave")


@pytest.mark.parametrize("call,error", [
    (lambda: st._pesos("$ 1.000,000"), "Importe no reconocido"),
    (lambda: st._spanish_day("ayer"), "Fecha del extracto"),
    (lambda: st._spanish_day("30 de Brumario 2026"), "Mes del extracto"),
    (lambda: st._amount_after(["Saldo", "texto", "otro"], 0), "Saldo del extracto"),
    (lambda: st._voluntary_period(["Periodo: 30 de Octubre 2026"]), "Periodo del extracto"),
])
def test_protection_figures_that_cannot_be_read_stop(call, error):
    with pytest.raises(st.StatementError, match=error):
        call()


def test_incomplete_protection_summaries_stop():
    with pytest.raises(st.StatementError, match="incompleto"):
        st.parse("PROTECCION_VOLUNTARIA", "202610", VOLUNTARY_CURRENT.replace(
            "Dinero que sacaste de tu cuenta. -$ 0", "Dinero que sacaste de tu cuenta.",
        ))
    with pytest.raises(st.StatementError, match="cesantías no encontrado"):
        st.parse("PROTECCION_CESANTIAS", "202609", SEVERANCE.replace("$ -99.999 ", ""))


def test_only_peso_and_dollar_lines_pair_and_only_pesos_cancel_out():
    euro = st.Statement("TARJETA_VISA", "0002", date(2026, 1, 1), date(2026, 1, 31), [
        st.Movement(date(2026, 1, 5), "TIENDA", 1000, "EUR", "purchase"),
    ])
    assert st.pair_internal([euro]) == []
    dollars = st.Movement(date(2026, 1, 5), "PAGO", 1000, "USD", "card_payment")
    assert st._same_money(dollars, dollars) is False


# ---------------------------------------------------------------- what the reconciliation reports


class SuggestingModel:
    def __init__(self, url, model):
        pass

    def suggest_categories(self, merchants, categories, examples=None):
        return {"suggestions": [{"merchant": merchant, "category": categories[0]} for merchant in merchants]}


class FailingModel(SuggestingModel):
    def suggest_categories(self, merchants, categories, examples=None):
        from shared.local_model import LocalModelError

        raise LocalModelError("Ollama no responde")


def test_statement_purchases_get_suggested_categories_and_a_silent_model_is_reported(
    store, tmp_path, preferences, monkeypatch, capsys,
):
    texts = {"Extracto_1_202601_TARJETA_MASTERCARD_0002.pdf": CARD, "otro.pdf": "no es un extracto"}
    result = run_reconcile(store, tmp_path, preferences, monkeypatch, texts, model=SuggestingModel)
    assert result["categories_proposed"] > 0
    assert store.state()["category_suggestions"]
    other = Store(tmp_path / "otro.sqlite3")  # a first reading, so its purchases reach the model
    other.configure(preferences.to_dict())
    run_reconcile(other, tmp_path, preferences, monkeypatch, texts, model=FailingModel)
    assert "Ollama no respondio" in capsys.readouterr().out


def test_card_digits_name_only_configured_card_accounts(tmp_path, make_preferences, monkeypatch):
    preferences = make_preferences(accounts=["Tarjeta de crédito Visa"])
    store = Store(tmp_path / "close.sqlite3")
    store.configure(preferences.to_dict())
    monkeypatch.setattr(store, "card_statement_suffixes", lambda owner: [
        ("TARJETA_VISA", "0002"), ("TARJETA_AMEX", "0005"),
    ])
    assert app.card_accounts(store, "titular1", preferences) == {"0002": "Tarjeta de crédito Visa"}


def test_without_registers_there_is_no_credit_import_and_coverage_changes_are_reported(
    store, tmp_path, preferences, monkeypatch, capsys,
):
    update_close()  # configured, but without registers
    with pytest.raises(ValueError, match="No hay registros de crédito"):
        app.import_credit_ledgers(store, tmp_path, preferences)
    monkeypatch.setattr(store, "update_reconciled_coverage", lambda today: {"reconciled": ["2026-01"], "revoked": ["2026-02"]})
    app.refresh_reconciled_coverage(store, preferences)
    output = capsys.readouterr().out
    assert "Meses conciliados con los extractos: 2026-01." in output
    assert "Atencion: meses que dejaron de estar conciliados: 2026-02." in output


def test_a_credit_is_never_the_payment_medium_of_its_instalments(store):
    store.import_message("ledger:CREDITO:4444:payroll", [statement_line(
        "payroll", "Cuota quincenal", id="ledger:a", message_id="ledger:CREDITO:4444:payroll",
        account="Crédito Carro", kind="loan")])
    store.import_message("ledger:CREDITO:4444:bonus", [statement_line(
        "bonus", "Abono a capital", id="ledger:b", message_id="ledger:CREDITO:4444:bonus",
        account="Crédito Carro", kind="loan")])
    store.import_message("ledger:HIPOTECARIO:3344:own", [statement_line(
        "own", "Cuota", id="ledger:c", message_id="ledger:HIPOTECARIO:3344:own",
        account="Crédito Casa", kind="loan")])
    # A new credit without a register: its statement does not say where the money came from.
    new = st.parse("CREDITO", "202602", CREDIT)
    report = st.reconcile([new], [], date(2026, 1, 1))
    store.record_statements(report.checks(), [st.missing_event(c, "Otros gastos", "Otros ingresos") for c in report.missing])
    store.import_message("debit", [statement_line(
        "debit", "Pago de credito", id="debit", message_id="debit", account="Cuenta de ahorros", kind="loan")])
    store.import_message("buy", [statement_line("buy", "Tienda", id="buy", message_id="buy")])
    paid = {row["id"]: row["paid_with"] for row in store.state()["transactions"]}
    assert (paid["ledger:a"], paid["ledger:b"], paid["ledger:c"]) == ("Nómina", "Nómina", "Cuenta de ahorros")
    statement_loan = next(row for row in store.state()["transactions"] if row["id"].startswith("stmt:"))
    assert statement_loan["kind"] == "loan" and statement_loan["paid_with"] == ""
    assert paid["debit"] is None and paid["buy"] is None  # their account already says it
    assert "message_id" not in store.state()["transactions"][0]


def test_a_removed_register_still_covers_the_statements_up_to_its_last_payment(store):
    store.import_message("ledger:CREDITO:4444:payroll", [statement_line(
        "payroll", "Cuota quincenal", id="ledger:a", message_id="ledger:CREDITO:4444:payroll",
        account="Crédito Carro", kind="loan", day="2026-02-03")])
    covered = st.parse("CREDITO", "202602", CREDIT)
    later = st.parse("CREDITO", "202603", CREDIT.replace("2/05/2026", "3/05/2026"))
    other = st.parse("CREDITO", "202602", CREDIT.replace("5550004444", "5550005555"))
    ends = store.register_ends()
    assert ends == {("titular1", "CREDITO", "4444"): "2026-02-03"}
    app.drop_register_movements([covered, later, other], [], ends)
    assert covered.movements == []  # the register gave this period
    assert [m.hint for m in later.movements] == ["loan"]  # after the register: the statement is the source
    assert [m.hint for m in other.movements] == ["loan"]  # a credit without a register


def test_the_payroll_income_follows_a_later_known_ordinary_instalment(store):
    june = st.parse("CREDITO", "202602", CREDIT.replace("TOTAL 450,000.00 451,000.00", "TOTAL 400,000.00 400,000.00"))
    report = st.reconcile([june], [], date(2026, 1, 1))
    store.record_statements(report.checks(), [st.missing_event(c, "Otros gastos", "Otros ingresos") for c in report.missing])
    store.set_payroll_deduction("titular1", "4444")
    loan = next(row for row in store.state()["transactions"] if row["kind"] == "loan")
    store.decide(loan["id"], "family")
    payroll = "payroll:" + loan["id"]
    assert {r["id"]: r for r in store.state()["transactions"]}[payroll]["amount_minor"] == 40000000
    # The previous statement arrives later: its instalment due is the ordinary one.
    january = st.parse("CREDITO", "202601", CREDIT.replace("2/05/2026", "1/05/2026").replace(
        "TOTAL 450,000.00 451,000.00", "TOTAL 0.00 300,000.00"))
    store.record_statements(st.Reconciliation([january], [], []).checks(), [])
    store.decide(loan["id"], "family")
    assert {r["id"]: r for r in store.state()["transactions"]}[payroll]["amount_minor"] == 30000000


def test_a_fund_summary_row_with_too_few_figures_gives_no_balance():
    short = FUND.replace("5.000,00 50,00 1.204.950,00 12,00000000", "5.000,00 50,00")
    with pytest.raises(st.StatementError, match="sin nuevo saldo"):
        st.parse("FIDUCUENTA", "202601", short)


@pytest.mark.parametrize("read,error", [
    (lambda data: st.decrypt_text(data, ""), st.StatementError),
    (invesbot._pdf_text, invesbot.ReportError),
])
def test_a_pdf_that_never_ends_is_unreadable(monkeypatch, read, error):
    from tests.hostile_pdf import endless_pdf

    monkeypatch.setattr("shared.pdf_text.PDF_SECONDS", 1.0)
    with pytest.raises(error, match="ilegible"):
        read(endless_pdf())


def test_an_unverified_statement_read_in_layout_is_unreadable_when_its_page_never_ends(monkeypatch):
    from tests.hostile_pdf import wide_text_pdf

    calls = []
    real = st.isolated_layout_texts
    monkeypatch.setattr(st, "isolated_layout_texts", lambda *args: calls.append(args) or real(*args))
    data = wide_text_pdf(8000)
    with pytest.raises(st.StatementError, match="ilegible"):
        st.decrypt_text(data, "", layout=True, reading=st.ReadingTime(2), isolated=True)
    assert len(calls) == 1
    # A verified statement, or one read without layout, stays in this process.
    small = wide_text_pdf(3, gap=50)
    assert st.decrypt_text(small, "", layout=True) == st.decrypt_text(small, "", layout=True, isolated=True)
    st.decrypt_text(small, "", isolated=True)
    assert len(calls) == 2


def test_an_unverified_statement_never_changes_the_kind_of_a_movement(preferences):
    from types import SimpleNamespace

    def matched(verified: bool):
        statement = st.Statement("TARJETA_VISA", "0002", date(2026, 1, 1), date(2026, 1, 31), verified=verified)
        # The kind is not in the id: a forged copy of the line can give it another one.
        candidate = st.Candidate(statement, st.Movement(date(2026, 1, 5), "TIENDA FICTICIA", 1000, "COP", "income"))
        return candidate, st.line_id(candidate)

    real, fake = matched(True), matched(False)
    assert real[1] == fake[1]
    assert app._statement_kinds(SimpleNamespace(matched=[fake]), preferences) == {}
    assert app._statement_kinds(SimpleNamespace(matched=[real]), preferences) == {real[1]: "income"}


REAL_SAVINGS, FAKE_SAVINGS = "Extracto_1_202603_CTA_AHORROS_0001.pdf", "Extracto_9_202603_CTA_AHORROS_9999.pdf"


def run_with_fake_savings(store, tmp_path, preferences, monkeypatch) -> dict:
    """A genuine savings statement and an unverified copy of it with an invented account."""
    return run_reconcile(
        store, tmp_path, preferences, monkeypatch,
        {FAKE_SAVINGS: SAVINGS.replace("12345670001", "99999999999"), REAL_SAVINGS: SAVINGS},
        files={FAKE_SAVINGS: StatementFile(FAKE_SAVINGS, FAKE_SAVINGS.encode(), RECEIVED, verified=False)},
    )


def test_an_unverified_statement_leaves_no_balance_card_or_period(store, tmp_path, preferences, monkeypatch):
    run_with_fake_savings(store, tmp_path, preferences, monkeypatch)
    with store.connect() as db:
        assert [row["suffix"] for row in db.execute("SELECT suffix FROM statement_checks")] == ["0001"]
    for row in store.state()["transactions"]:
        store.decide(row["id"], "exclude")
    run_reconcile(store, tmp_path, preferences, monkeypatch, {REAL_SAVINGS: SAVINGS})
    assert store.update_reconciled_coverage(date(2026, 6, 1))["reconciled"] == ["2026-01", "2026-02", "2026-03"]
    run_with_fake_savings(store, tmp_path, preferences, monkeypatch)
    assert store.update_reconciled_coverage(date(2026, 6, 1))["revoked"] == []


def test_an_unverified_statement_never_takes_the_movements_of_a_verified_one(store, tmp_path, preferences, monkeypatch):
    store.import_message("m", [movement("known", day="2026-01-05", amount_minor=5000000, kind="card_payment")])
    run_with_fake_savings(store, tmp_path, preferences, monkeypatch)
    rows = [row for row in store.state()["transactions"] if row["amount_minor"] == 5000000]
    assert sorted((row["id"] == "known", row["note"]) for row in rows) == [(False, UNVERIFIED_NOTE), (True, None)]


def test_an_unverified_notice_never_joins_a_statement_line(store):
    line = statement_line("a", "TIENDA FICTICIA", message_id="statement:TARJETA_VISA:0002:2026-01-15")
    store.record_statements([], [line])
    for name, note in (("fake", UNVERIFIED_NOTE), ("real", None)):
        store.import_message("m-" + name, [movement(name, day="2026-01-10", amount_minor=1000, note=note)])
    rows = {row["id"]: row for row in store.state()["transactions"]}
    assert set(rows) == {"stmt:a", "fake"}  # the genuine one, read later, completes the line
    assert rows["fake"]["note"].startswith("Posible duplicado de 1 movimiento del extracto")
    assert rows["fake"]["note"].endswith(UNVERIFIED_NOTE)


def test_a_verified_notice_never_joins_the_line_of_an_unverified_statement(store):
    line = statement_line(
        "forged", "TIENDA FICTICIA", message_id="statement:TARJETA_VISA:0002:2026-01-15", note=UNVERIFIED_NOTE,
    )
    store.record_statements([], [line])
    store.import_message("m-real", [movement("real", day="2026-01-10", amount_minor=1000)])
    rows = {row["id"]: row for row in store.state()["transactions"]}
    assert set(rows) == {"stmt:forged", "real"}  # the genuine movement is kept
    with store.connect() as db:
        assert db.execute("SELECT message_id FROM transactions WHERE id='stmt:forged'").fetchone()[0] == line["message_id"]
    assert rows["real"]["note"].startswith("Posible duplicado de 1 movimiento del extracto")
    assert UNVERIFIED_NOTE not in rows["real"]["note"]


def test_a_new_statement_line_takes_a_reviewed_month_back_to_partial(store):
    store.coverage("2026-01", "reviewed", "Revisado a mano.")
    store.record_statements([], [statement_line("a", "TIENDA FICTICIA")])
    with store.connect() as db:
        assert db.execute("SELECT status FROM coverage WHERE month='2026-01'").fetchone()[0] == "partial"
    store.coverage("2026-01", "reviewed", "Revisado otra vez.")
    store.record_statements([], [statement_line("a", "TIENDA FICTICIA")])  # nothing new
    with store.connect() as db:
        assert db.execute("SELECT status FROM coverage WHERE month='2026-01'").fetchone()[0] == "reviewed"


def test_the_unverified_statements_of_a_run_share_the_time_to_read_them(store, tmp_path, preferences, monkeypatch):
    names = [REAL_SAVINGS, FAKE_SAVINGS, "Extracto_8_202603_CTA_AHORROS_8888.pdf"]
    given = []
    run_reconcile(
        store, tmp_path, preferences, monkeypatch, dict.fromkeys(names, SAVINGS), readings=given,
        files={name: StatementFile(name, name.encode(), RECEIVED, verified=False) for name in names[1:]},
    )
    (real, verified), (fake, isolated), (other, also) = given
    assert real is None and fake is other is not None
    assert not verified and isolated and also


def test_an_unverified_statement_of_an_owner_without_password_waits_and_never_stops_the_run(
    store, tmp_path, preferences, monkeypatch,
):
    monkeypatch.setattr(app, "statement_settings", lambda: {
        "passwords": {"titular2": "clave"}, "approved_senders": ["banco@example.test"],
    })
    unverified = StatementFile(REAL_SAVINGS, REAL_SAVINGS.encode(), RECEIVED, verified=False)
    result = run_reconcile(
        store, tmp_path, preferences, monkeypatch, {REAL_SAVINGS: SAVINGS}, files={REAL_SAVINGS: unverified},
    )
    assert result["statements"] == 0 and store.state()["transactions"] == []
    [queued] = store.queued_failures()
    assert (queued["subject"], queued["field"]) == (REAL_SAVINGS, app.STATEMENT_FIELD)
    with pytest.raises(ValueError, match="Falta la contraseña de los extractos de titular1"):
        run_reconcile(store, tmp_path, preferences, monkeypatch, {REAL_SAVINGS: SAVINGS})
