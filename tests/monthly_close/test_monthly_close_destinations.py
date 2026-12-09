"""Destinations of Titular uno's payments, read from fictitious bank sentences."""
from __future__ import annotations

import pytest

from monthly_close.destinations import (
    OWN_NOT_REGISTERED_REASON, QR_NOT_OWN_REASON, assign_destinations, notice_destinations,
)
from monthly_close.domain import Preferences
from monthly_close.extraction import Mail, extract
from monthly_close.store import Store
from builders import SENDER, FakeExtractionModel

RECEIVED = "2026-03-01T15:00:00Z"


@pytest.fixture
def preferences(make_preferences) -> Preferences:
    return make_preferences()  # no excluded accounts


@pytest.mark.parametrize(("text", "expected"), [
    ("Bancolombia: Transferiste $120,000\ndesde tu cuenta *0001 a la cuenta * 12345670007 el 04/08/2026",
     [(12000000, "tr:12345670007")]),
    ("Transferiste $38,700.00 por QR desde tu cuenta 0001 a la cuenta 7433, el 2026/08/04 10:00",
     [(3870000, "tr:7433")]),
    ("Bancolombia: Transferiste $45,000 a la llave @Tienda.Ficticia desde tu cuenta *0001 a PERSONA FICTICIA el 01/03/2026",
     [(4500000, "bb:@tienda.ficticia")]),
    ("Transferiste $45,000 a la llave 3000000042 desde tu cuenta *0001 a PERSONA FICTICIA el 01/03/2026",
     [(4500000, "bb:3000000042")]),
    ("Bancolombia: Pagaste $12,500 por codigo QR desde tu cuenta *0001 a la llave 3000000099 el 01/03/2026",
     [(1250000, "qr:3000000099")]),
    ("Retiraste $200,000 de tu cuenta de inversion *ab12 fondo de inversion Fiducuenta el 01/03/2026",
     [(20000000, "fd:ab12")]),
    # The bank glues the account number to the next word; earlier notices were stored with this key.
    ("Retiraste $3,733,606.00 de tu cuenta de inversión *0425del fondo de inversión colectiva Fiducuenta el 2026/12/01",
     [(373360600, "fd:5del")]),
    ("Compraste $ 1.234,56 en Tienda con Tarjeta A.", []),
    ("Recibiste una transferencia de PERSONA por $50,000 en tu cuenta *0001", []),
])
def test_destination_is_read_only_from_fixed_sentences(text, expected):
    assert notice_destinations(text) == expected


@pytest.mark.parametrize("model_merchant", [
    "fondo de inversión colectiva Fiducuenta", "Fiducuenta", "Bancolombia",
])
def test_a_fund_withdrawal_takes_the_fund_named_by_the_bank(preferences, model_merchant):
    mail = notice(
        "Novedades en tu inversión. Retiraste $3,733,606.00 de tu cuenta de inversión *0425del fondo "
        "de inversión colectiva Fiducuenta el 2026/12/01 a las 12:10:05."
    )
    model = FakeExtractionModel(
        merchant=model_merchant, amount_text="$3,733,606.00", kind="unknown", category="Otros gastos",
    )
    event = extract(mail, preferences, model)[0]
    assert (event["merchant"], event["kind"], event["group_key"]) == ("Fiducuenta", "unknown", "fd:5del")


def test_a_fund_sentence_with_another_or_unreadable_amount_keeps_the_merchant(preferences):
    mail = notice(
        "Retiraste $1,23,4 de tu cuenta de inversión *0425del fondo de inversión colectiva Fiducuenta "
        "el 2026/12/01. Saldo retirado: $500.000."
    )
    model = FakeExtractionModel(merchant="Fiducuenta", amount_text="$500.000", kind="unknown", category="Otros gastos")
    assert extract(mail, preferences, model)[0]["merchant"] == "Fiducuenta"
    other = notice(
        "Retiraste $300.000 de tu cuenta de inversión *0425del fondo de inversión colectiva Fiducuenta "
        "el 2026/12/01. Ajuste: $500.000 de tu fondo."
    )
    model = FakeExtractionModel(merchant="tu fondo", amount_text="$500.000", kind="unknown", category="Otros gastos")
    assert extract(other, preferences, model)[0]["merchant"] == "tu fondo"


@pytest.mark.parametrize(("sentence", "model_merchant"), [
    ("Recibiste un pago de Nomina de EMPRESA FICTICIA SAS por $2,500,000 en tu cuenta *0001", "Nomina de EMPRESA FICTICIA SAS"),
    ("Recibiste un pago de Nómina de EMPRESA FICTICIA SAS por $2,500,000 en tu cuenta *0001", "Bancolombia"),
    ("Recibiste un pago PROVEEDOR de EMPRESA FICTICIA SAS por $2,500,000 en tu cuenta *0001", "PROVEEDOR de EMPRESA FICTICIA SAS"),
    ("Recibiste un pago proveedor de EMPRESA FICTICIA SAS por $2,500,000 en tu cuenta *0001", "PROVEEDOR"),
])
def test_a_received_payment_takes_the_payer_named_by_the_bank(preferences, sentence, model_merchant):
    mail = notice(f"Bancolombia te informa. {sentence} el 01/03/2026 a las 10:00.")
    model = FakeExtractionModel(merchant=model_merchant, amount_text="$2,500,000", kind="income", category="Nómina")
    assert extract(mail, preferences, model)[0]["merchant"] == "EMPRESA FICTICIA SAS"


def test_a_payment_sentence_with_another_amount_keeps_the_merchant(preferences):
    mail = notice(
        "Recibiste un pago de Nomina de EMPRESA FICTICIA SAS por $2,500,000 en tu cuenta *0001. "
        "Ajuste de $40,000 de PERSONA FICTICIA."
    )
    model = FakeExtractionModel(merchant="PERSONA FICTICIA", amount_text="$40,000", kind="income", category="Otros ingresos")
    assert extract(mail, preferences, model)[0]["merchant"] == "PERSONA FICTICIA"


def test_ambiguous_destination_is_left_empty():
    source = (
        "Transferiste $10,000 desde tu cuenta *0001 a la cuenta *0007 el 01/03/2026. "
        "Transferiste $10,000 desde tu cuenta *0001 a la cuenta *0008 el 01/03/2026."
    )
    events = assign_destinations([{"amount_minor": 1000000}, {"amount_minor": 5}], source)
    assert [event["group_key"] for event in events] == [None, None]


def test_new_notices_store_their_destination(preferences, tmp_path):
    class NoModel:
        def complete_json(self, system, user):
            raise AssertionError("Esta frase fija no se envia a Ollama.")

    mail = Mail("m1", "avisos@example.test", "Alertas", RECEIVED,
                "Transferiste $120,000 desde tu cuenta *0001 a la cuenta *0007 el 04/08/2026.")
    events = extract(mail, preferences, NoModel())
    assert events[0]["group_key"] == "tr:0007"
    store = Store(tmp_path / "close.sqlite3")
    store.configure(preferences.to_dict())
    store.set_owner_account("titular2", "0007")
    store.import_message("m1", events)
    row = store.state()["transactions"][0]
    assert (row["group"], row["between_owners"]) == ("tr:0007", 1)


def titular1_row(event_id: str, amount: int, kind: str = "transfer") -> dict:
    return {
        "id": event_id, "message_id": f"msg-{event_id}", "day": "2026-03-01", "merchant": "Bancolombia",
        "account": "Desconocida", "amount_minor": amount, "currency": "COP", "category": "Otros gastos",
        "kind": kind, "decision": None, "reason": "Revisar.",
    }


class NoModel:
    def complete_json(self, system, user):
        raise AssertionError("Esta frase fija no se envia a Ollama.")


def notice(body: str) -> Mail:
    return Mail("m-fixed", "avisos@example.test", "Alertas", RECEIVED, body)


def test_card_abono_by_someone_else_is_a_card_payment_never_income(preferences):
    events = extract(notice(
        "Bancolombia: PERSONA FICTICIA hizo un abono por $482,000 a tu tarjeta de credito "
        "terminada en **1234, el 11/04/2026 11:23."
    ), preferences, NoModel())
    assert [(e["kind"], e["merchant"], e["amount_minor"], e["day"], e["time"], e["decision"]) for e in events] == [
        ("card_payment", "Abono de PERSONA FICTICIA a la tarjeta *1234", 48200000, "2026-04-11", "11:23", None),
    ]


def test_transfer_to_a_key_keeps_the_recipient_and_is_never_income(preferences):
    events = extract(notice(
        "Bancolombia: USUARIO, transferiste $69,244.00 a la llave @ficticia547 desde tu cuenta *0001 "
        "a PERSONA DE PRUEBA el 06/05/26 a las 11:19."
    ), preferences, NoModel())
    event = events[0]
    assert (event["kind"], event["merchant"], event["day"], event["time"]) == (
        "transfer", "PERSONA DE PRUEBA", "2026-05-06", "11:19",
    )
    assert (event["group_key"], event["note"]) == ("bb:@ficticia547", "Bre-B a la llave @ficticia547")


def test_qr_payment_to_a_key_is_read_without_the_model(preferences):
    """Ollama read "pagaste ... desde tu cuenta" as a card payment and returned nothing."""
    events = extract(notice(
        "Bancolombia: USUARIO, pagaste $12,500.00 por codigo QR desde tu cuenta *0001 a la llave\n"
        "3000000099 el 06/04/2026 a las 16:51. Pagar con codigo QR es facil y de una."
    ), preferences, NoModel())
    assert [
        (e["kind"], e["merchant"], e["amount_minor"], e["day"], e["time"], e["group_key"], e["decision"])
        for e in events
    ] == [("transfer", "Pago QR a llave 3000000099", 1250000, "2026-04-06", "16:51", "qr:3000000099", None)]


def test_payment_to_a_business_from_a_product_is_read_without_the_model(preferences):
    events = extract(notice(
        "Todo salio bien con tus movimientos Bancolombia: Pagaste $350,000.00 a CONJUNTO RESIDENCIAL\n"
        "FICTICIO desde tu producto *0001 el 05/05/2026 10:20:30. ¿Dudas? Llamanos."
    ), preferences, NoModel())
    assert [(e["kind"], e["merchant"], e["amount_minor"], e["day"], e["time"], e["decision"]) for e in events] == [
        ("purchase", "CONJUNTO RESIDENCIAL FICTICIO", 35000000, "2026-05-05", "10:20", None),
    ]


def test_scheduled_invesbot_contribution_is_an_investment_never_income(preferences):
    """Ollama called it income; the notice has no date, so it takes the day it arrived."""
    events = extract(notice(
        "Bancolombia: Realizamos la inversión que programaste por COP $ 150.000,00 a tu plan\n"
        "Plan Ficticio en Invesbot. Recibe tus rendimientos cada mes."
    ), preferences, NoModel())
    assert [(e["kind"], e["category"], e["merchant"], e["amount_minor"], e["day"], e["decision"]) for e in events] == [
        ("investment", "Inversiones", "Invesbot Plan Ficticio", 15000000, "2026-03-01", None),
    ]


@pytest.mark.parametrize("body", [
    "Transferiste COP $ 150.000,00 a tu inversión Plan Ficticio. Gracias por invertir.",
    "Transferiste $ COP $ 150.000,00 a tu inversión Plan Ficticio.",
    "Adicionaste COP $ 150.000,00 a tu plan Plan Ficticio en Invesbot.",
])
def test_every_wording_of_an_invesbot_contribution_is_the_same_plan(preferences, body):
    events = extract(notice(body), preferences, NoModel())
    assert [(e["kind"], e["merchant"], e["amount_minor"]) for e in events] == [
        ("investment", "Invesbot Plan Ficticio", 15000000),
    ]


@pytest.mark.parametrize("body", [
    "Ya ingresamos los COP $ 150.000,00 que transferiste a tu inversión Plan Ficticio.",
    "Retiramos COP $ 150.000,00 y los agregamos a tu inversión Plan Ficticio.",
    "El 14 de octubre tomaremos de tu cuenta de ahorros los COP $ 150.000 que elegiste sumar cada mes a tu inversión.",
    "Asegúrate de tener $150.000,00 COP en tu producto origen cuenta bancaria.",
])
def test_invesbot_notices_without_money_of_their_own_leave_no_movement(preferences, body):
    """The statement shows one debit per contribution: these repeat, confirm or announce it."""
    assert extract(notice(body), preferences, NoModel()) == []


def test_received_transfer_is_income_with_its_sender(preferences):
    events = extract(notice(
        "Bancolombia: USUARIO, recibiste una transferencia de PERSONA FICTICIA por $17,000.00 en tu "
        "cuenta *0001 conectada a la llave 3000000000 el 02/11/26 a las 12:26."
    ), preferences, NoModel())
    assert [(e["kind"], e["merchant"], e["category"], e["amount_minor"]) for e in events] == [
        ("income", "PERSONA FICTICIA", "Transferencia recibida", 1700000),
    ]


def test_fixed_sentences_wrapped_across_lines_are_still_read_without_the_model(preferences):
    """The real case: the mail wraps the sentence ("...hizo\\nun abono...") and Ollama got it wrong."""
    abono = extract(notice(
        "Todo salio bien con tus movimientos Bancolombia: PERSONA FICTICIA hizo\r\nun abono por $482,000 a tu "
        "tarjeta de credito\nterminada en **1234, el 11/04/2026"
    ), preferences, NoModel())
    assert [(e["merchant"], e["amount_minor"], e["day"]) for e in abono] == [
        ("Abono de PERSONA FICTICIA a la tarjeta *1234", 48200000, "2026-04-11"),
    ]
    key = extract(notice(
        "Bancolombia: USUARIO, transferiste $69,244.00 a la\nllave @ficticia547 desde tu\ncuenta *0001 "
        "a PERSONA DE PRUEBA el 06/05/26"
    ), preferences, NoModel())
    assert [(e["merchant"], e["day"]) for e in key] == [("PERSONA DE PRUEBA", "2026-05-06")]
    received = extract(notice(
        "Bancolombia: USUARIO, recibiste una\ntransferencia de PERSONA FICTICIA por $17,000.00 en tu\n"
        "cuenta *0001 el 02/11/26"
    ), preferences, NoModel())
    assert [(e["kind"], e["merchant"]) for e in received] == [("income", "PERSONA FICTICIA")]


def test_transfer_to_an_own_registered_account_is_an_own_transfer(preferences):
    mail = notice("Transferiste $800,000.00 desde tu cuenta 0001 a la cuenta *3000005586 el 09/07/2026 a las 16:50.")
    assert extract(mail, preferences, NoModel())[0]["kind"] == "transfer"
    event = extract(mail, preferences, NoModel(), ["5586"])[0]
    assert (event["kind"], event["group_key"]) == ("own_transfer", "tr:3000005586")


def test_qr_payment_to_a_key_that_is_not_own_is_never_an_own_transfer(preferences):
    """The model may read the payer's name and call a QR payment an own transfer."""
    mail = Mail(
        "m-qr", SENDER, "Alertas", RECEIVED,
        "USUARIO, pagaste $ 1.234,56 por codigo QR desde tu cuenta *0001 a la llave 3000004817",
    )
    model = FakeExtractionModel(merchant="USUARIO", kind="own_transfer", category="Otros gastos")
    event = extract(mail, preferences, model, ["0001"])[0]
    assert (event["kind"], event["group_key"]) == ("transfer", "qr:3000004817")
    own_key = extract(mail, preferences, model, ["4817"])[0]
    assert own_key["kind"] == "own_transfer"


def test_a_transfer_to_a_person_is_never_an_own_transfer(preferences):
    """«desde tu cuenta» names where the money leaves from, not where it arrives."""
    mail = notice("Transferiste $85.000 a PERSONA FICTICIA desde tu cuenta de ahorros *0222 el 12/10/2026.")
    model = FakeExtractionModel(
        merchant="PERSONA FICTICIA", amount_text="$85.000", kind="own_transfer", category="Otros gastos",
    )
    for own_accounts in (None, ["0222"], ["7788"]):
        event = extract(mail, preferences, model, own_accounts)[0]
        assert event["kind"] == "transfer"
        assert "no es una cuenta tuya registrada" in event["reason"]


def test_an_own_transfer_needs_a_registered_destination_the_notice_names(preferences):
    mail = notice("Enviaste $300.000 desde tu cuenta de ahorros *0222 a la cuenta *7788. Fecha: 15/10/2026.")
    model = FakeExtractionModel(
        merchant="cuenta *7788", amount_text="$300.000", kind="own_transfer", category="Otros gastos",
    )
    assert extract(mail, preferences, model, ["7788"])[0]["kind"] == "own_transfer"
    assert extract(mail, preferences, model, ["5555"])[0]["kind"] == "transfer"
    assert extract(mail, preferences, model)[0]["kind"] == "transfer"
    # The notice's destination decides even when the model copies the source account.
    source_copied = FakeExtractionModel(
        merchant="cuenta de ahorros *0222", amount_text="$300.000", kind="own_transfer", category="Otros gastos",
    )
    event = extract(mail, preferences, source_copied, ["7788"])[0]
    assert (event["kind"], event["group_key"]) == ("own_transfer", "tr:7788")
    # The merchant is the destination the notice names, as the fixed reader writes it.
    assert event["merchant"] == "cuenta *7788"


def test_the_source_account_never_makes_an_own_transfer(preferences):
    """The model often copies the source account, which is usually a registered own one."""
    to_person = notice("Transferiste $85.000 a PERSONA FICTICIA desde tu cuenta de ahorros *0222 el 12/10/2026.")
    model = FakeExtractionModel(
        merchant="cuenta de ahorros *0222", amount_text="$85.000", kind="own_transfer", category="Otros gastos",
    )
    assert extract(to_person, preferences, model, ["0222"])[0]["kind"] == "transfer"
    qr = Mail(
        "m-qr", SENDER, "Alertas", RECEIVED,
        "Pagaste $ 1.234,56 por codigo QR desde tu cuenta *0222 a la llave 3000009999",
    )
    model = FakeExtractionModel(merchant="cuenta *0222", kind="own_transfer", category="Otros gastos")
    event = extract(qr, preferences, model, ["0222"])[0]
    assert (event["kind"], event["reason"]) == ("transfer", QR_NOT_OWN_REASON)


def test_a_short_destination_number_keeps_the_merchant(preferences):
    mail = notice("Enviaste $300.000 desde tu cuenta corriente *0222 a la cuenta *12. Fecha: 15/10/2026.")
    model = FakeExtractionModel(
        merchant="cuenta corriente *0222", amount_text="$300.000", kind="transfer", category="Otros gastos",
    )
    event = extract(mail, preferences, model)[0]
    assert (event["merchant"], event["group_key"]) == ("cuenta corriente *0222", "tr:12")


def test_a_current_account_source_still_finds_the_destination(preferences):
    mail = notice("Enviaste $300.000 desde tu cuenta corriente *0222 a la cuenta *7788. Fecha: 15/10/2026.")
    model = FakeExtractionModel(
        merchant="cuenta corriente *0222", amount_text="$300.000", kind="transfer", category="Otros gastos",
    )
    event = extract(mail, preferences, model)[0]
    assert (event["merchant"], event["group_key"]) == ("cuenta *7788", "tr:7788")


def test_a_transfer_merchant_that_names_the_destination_is_kept(preferences):
    mail = notice("Enviaste $300.000 desde tu cuenta de ahorros *0222 a la cuenta *7788. Fecha: 15/10/2026.")
    model = FakeExtractionModel(
        merchant="la cuenta *7788", amount_text="$300.000", kind="transfer", category="Otros gastos",
    )
    assert extract(mail, preferences, model)[0]["merchant"] == "la cuenta *7788"


def test_stored_qr_own_transfers_become_transfers_keeping_the_decision(preferences, tmp_path):
    path = tmp_path / "close.sqlite3"
    store = Store(path)
    store.configure(preferences.to_dict())
    store.set_owner_account("titular1", "0099")
    store.import_message("msg-q", [
        {**titular1_row("q", 100, kind="own_transfer"), "group_key": "qr:4817"},
        {**titular1_row("f", 200, kind="own_transfer"), "group_key": "qr:9966", "decision": "family"},
        {**titular1_row("o", 300, kind="own_transfer"), "group_key": "qr:3000000099"},
        {**titular1_row("t", 400, kind="own_transfer"), "group_key": "tr:5555"},
        {**titular1_row("r", 500, kind="own_transfer"), "group_key": "tr:3000000099"},
        {**titular1_row("n", 600, kind="own_transfer")},
    ])
    rows = {row["id"]: row for row in Store(path).state()["transactions"]}
    assert {key: (row["kind"], row["decision"]) for key, row in rows.items()} == {
        "q": ("transfer", None), "f": ("transfer", "family"),
        "o": ("own_transfer", None), "t": ("transfer", None),
        "r": ("own_transfer", None), "n": ("own_transfer", None),
    }
    assert rows["q"]["reason"] == QR_NOT_OWN_REASON
    assert rows["t"]["reason"] == OWN_NOT_REGISTERED_REASON
    Store(path).decide("q", "personal", "Otros gastos")
    assert {row["id"]: row["decision"] for row in Store(path).state()["transactions"]}["q"] == "personal"


def test_a_lone_movement_gets_the_hour_its_notice_arrived(preferences):
    mail = Mail("m-hour", SENDER, "Alertas", RECEIVED, "Compraste $ 1.234,56 en Tienda con Tarjeta A.")
    event = extract(mail, preferences, FakeExtractionModel())[0]
    assert (event["day"], event["time"]) == ("2026-03-01", "10:00")  # 15:00 UTC in Bogota
    stated = extract(notice(
        "Bancolombia: USUARIO, transferiste $69,244.00 a la llave @ficticia547 desde tu cuenta *0001 "
        "a PERSONA DE PRUEBA el 01/03/26 a las 09:41."
    ), preferences, NoModel())[0]
    assert stated["time"] == "09:41"  # the hour the notice states wins
    earlier = extract(notice(
        "Bancolombia: USUARIO, transferiste $69,244.00 a la llave @ficticia547 desde tu cuenta *0001 "
        "a PERSONA DE PRUEBA el 27/02/26"
    ), preferences, NoModel())[0]
    assert earlier["time"] is None  # another day: the arrival hour says nothing about it


def test_merge_category_moves_movements_and_rules_and_removes_it(preferences, tmp_path):
    raw = preferences.to_dict()
    raw["categories"] = raw["categories"] + ["Predial", "Vivienda"]
    store = Store(tmp_path / "close.sqlite3")
    store.configure(raw)
    store.import_message("p1", [{**titular1_row("p1", 1000, kind="purchase"), "category": "Predial", "decision": "family"}])
    for event_id in ("p2", "p3"):
        store.import_message(f"msg-{event_id}", [titular1_row(event_id, 500, kind="purchase")])
    store.save_category_suggestions({
        "p2": {"category": "Predial", "source": "history"},
        "p3": {"category": "Compras", "source": "ollama"},
    }, replace=False)
    store.add_rule("IMPUESTO PREDIAL", "Predial", "family")
    assert store.merge_category("Predial", "Vivienda") == {"movements": 1, "rules": 1}
    row = next(r for r in store.state()["transactions"] if r["id"] == "p1")
    assert (row["category"], row["decision"], row["amount_minor"]) == ("Vivienda", "family", 1000)
    assert "Predial" not in store.preferences().categories
    assert store.rules()[0]["category"] == "Vivienda"
    assert Store(store.path).state()["category_suggestions"] == {
        "p2": {"category": "Vivienda", "source": "history"},
        "p3": {"category": "Compras", "source": "ollama"},
    }
    with pytest.raises(ValueError):
        store.merge_category("Predial", "Vivienda")


def test_an_amount_that_cannot_be_read_gives_no_destination():
    assert notice_destinations("Transferiste $12,34,5 desde tu cuenta *1234 a la cuenta 99887766") == []
