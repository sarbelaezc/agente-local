from __future__ import annotations

import re
import time
from contextlib import contextmanager
from email.message import EmailMessage

import httpx
import pytest

from monthly_close import extraction
from monthly_close.outlook import Candidate, OutlookError
from monthly_close.source_reader import parse_source, sender_verified
from monthly_close import main as app
from monthly_close.store import Store

CANDIDATE = Candidate("row-1", "avisos@example.test", "Compra Tienda")


def source(*, html: bool = False) -> str:
    message = EmailMessage()
    message["Authentication-Results"] = "mx.test; dmarc=pass header.from=example.test"
    message["Received"] = "from sender.test by outlook.test; Sun, 01 Mar 2026 02:15:00 +0000"
    message["From"] = "Avisos <avisos@example.test>"
    message["To"] = "test@example.test"
    message["Date"] = "Sat, 28 Feb 2026 21:14:00 -0500"
    message["Message-ID"] = "<transaction-1@example.test>"
    message["Subject"] = "Compra Tienda"
    if html:
        message.set_content(
            "<html><head><title>No extraer</title><style>oculto</style></head>"
            "<body><p>Compraste en Tienda</p><p>$ 1.234,56</p>"
            "<script>throw new Error('no ejecutar');</script></body></html>", subtype="html",
        )
    else:
        message.set_content("Compraste en Tienda $ 1.234,56.")
    message.add_attachment(b"do not decode", maintype="application", subtype="pdf", filename="test.pdf")
    return message.as_string()


@pytest.mark.parametrize(("results", "verified"), [
    (["spf=pass (sender IP is 1.2.3.4) smtp.mailfrom=b.test; dkim=pass header.d=example.test;"
      "dmarc=pass action=none header.from=example.test;compauth=pass reason=100"], True),
    (["mx.google.com; spf=pass; dmarc=pass (p=REJECT sp=REJECT dis=NONE) header.from=Example.test"], True),
    ([], False),
    (["mx.test; spf=pass; dkim=pass"], False),
    (["mx.test; dmarc=fail header.from=example.test"], False),
    (["mx.test; dmarc=permerror action=none header.from=example.test"], False),
    (["mx.test; dmarc=pass header.from=otro.test"], False),
    (["mx.test; dmarc=pass"], False),
    # Only the provider's own header counts, never one the sender wrote below it.
    (["mx.test; dmarc=fail header.from=example.test", "mx.test; dmarc=pass header.from=example.test"], False),
    # Nor a result the sender slips into a comment, a quoted value or a second segment.
    (["mx.test; spf=pass (; dmarc=pass header.from=example.test;) smtp.mailfrom=x"], False),
    (['mx.test; spf=pass smtp.mailfrom="; dmarc=pass header.from=example.test;"'], False),
    (["mx.test; dmarc=pass header.from=example.test; dmarc=fail header.from=example.test"], False),
    (["mx.test; dmarc=pass header.from=example.test" + " " * 20_000], False),
])
def test_the_sender_is_verified_only_by_the_providers_own_dmarc_result(results, verified):
    assert sender_verified(results, "avisos@example.test") is verified


@pytest.mark.parametrize(("checked", "verified"), [
    ("banco.test", True),  # Gmail names the organization's domain
    ("an.banco.test", True),
    ("otro.an.banco.test", False), ("anco.test", False), ("xbanco.test", False),
    ("test", False), (".test", False), ("", False),
])
def test_a_sender_in_a_subdomain_is_verified_by_its_organizations_domain(checked, verified):
    results = [f"mx.google.com; spf=pass; dmarc=pass (p=REJECT sp=REJECT dis=NONE) header.from={checked}"]
    assert sender_verified(results, "avisos@an.banco.test") is verified


def test_a_notice_is_read_the_same_with_or_without_a_verified_sender():
    raw = source()
    unverified = raw.replace("dmarc=pass", "dmarc=fail")
    assert parse_source(raw, CANDIDATE, "x").verified
    mail = parse_source(unverified, CANDIDATE, "x")
    assert not mail.verified and mail.body == parse_source(raw, CANDIDATE, "x").body


@pytest.mark.parametrize("start", [
    "Bancolombia: ANA", "transferiste $1.000 a la llave abc desde tu cuenta *1234 a", "pagaste $1.000 a", "compraste",
    "compraste COP", "compraste $1.000 en", "recibiste una transferencia de", "recibiste un pago de nomina de",
    "adicionaste $1.000 a tu plan", "retiraste $1.000 de tu cuenta de inversion *1 del fondo de inversion colectiva",
])
def test_long_runs_of_spaces_do_not_hold_the_fixed_sentences(start):
    text = start + " " * 39_000 + "x"
    patterns = [value for value in vars(extraction).values() if isinstance(value, re.Pattern)]
    started = time.perf_counter()
    for pattern in patterns:
        list(pattern.finditer(text))
    assert time.perf_counter() - started < 5


def test_source_checks_sender_subject_message_id_and_received_timezone():
    mail = parse_source(source(), CANDIDATE, "outlook.live.com")
    assert mail.sender == CANDIDATE.sender
    assert mail.subject == CANDIDATE.subject
    assert mail.received == "2026-03-01T02:15:00+00:00"
    assert mail.body.strip() == "Compraste en Tienda $ 1.234,56."
    assert "do not decode" not in mail.body
    assert len(mail.id) == 64


def test_conversation_id_is_not_used_as_persistent_message_identity():
    first = parse_source(source(), CANDIDATE, "outlook.live.com")
    moved = parse_source(
        source(), Candidate("another-row-id", CANDIDATE.sender, CANDIDATE.subject),
        "outlook.live.com",
    )
    other_message = parse_source(
        source().replace("<transaction-1@example.test>", "<transaction-2@example.test>"),
        CANDIDATE, "outlook.live.com",
    )
    assert first.id == moved.id
    assert first.id != other_message.id


def test_html_is_converted_without_loading_or_executing_resources():
    mail = parse_source(source(html=True), CANDIDATE, "outlook.live.com")
    assert "Compraste en Tienda" in mail.body
    assert "$ 1.234,56" in mail.body
    assert "no ejecutar" not in mail.body
    assert "No extraer" not in mail.body
    assert "oculto" not in mail.body


@pytest.mark.parametrize(("old", "new", "error"), [
    ("Avisos <avisos@example.test>", "Other <other@example.test>", "remitente"),
    ("Subject: Compra Tienda", "Subject: Otro asunto", "asunto"),
    ("Message-ID: <transaction-1@example.test>\n", "", "Message-ID"),
    ("Message-ID: <transaction-1@example.test>", "Message-ID: invalid", "Message-ID"),
    ("Date: Sat, 28 Feb 2026 21:14:00 -0500", "Date: invalid", "Date"),
    ("02:15:00 +0000", "02:15:00 -0000", "zona horaria"),
    ("Date: Sat, 28 Feb 2026 21:14:00 -0500", "Date: Sat, 28 Feb 2026 21:14:00 -0000", "zona horaria"),
])
def test_source_identity_or_dates_cannot_be_guessed(old, new, error):
    with pytest.raises(OutlookError, match=error):
        parse_source(source().replace(old, new), CANDIDATE, "outlook.live.com")


@pytest.mark.parametrize("header", ["From", "Subject", "Message-ID", "Date"])
def test_duplicate_critical_headers_stop(header):
    raw = source()
    line = next(line for line in raw.splitlines() if line.startswith(header + ":"))
    with pytest.raises(OutlookError, match=header):
        parse_source(line + "\n" + raw, CANDIDATE, "outlook.live.com")


@pytest.fixture
def pilot(tmp_path, monkeypatch, categories):
    store = Store(tmp_path / "pilot.sqlite3")
    store.configure({
        "location": "Prueba", "timezone": "America/Bogota", "currency": "COP",
        "accounts": ["Tarjeta A"], "excluded_accounts": [],
        "transfer_label": "Familiar", "ask_savings": True, "ask_people": True,
        "approved_senders": [CANDIDATE.sender], "categories": categories,
        "confidential_confirmed": True,
    })

    class Reader:
        def candidate(self):
            return CANDIDATE

        def read(self, candidate):
            return parse_source(source(), candidate, "outlook.live.com")

    @contextmanager
    def fake_source(data_dir, settings, approved_senders):
        assert approved_senders == [CANDIDATE.sender]
        yield Reader()

    monkeypatch.setattr(app, "open_source", fake_source)
    settings = {"ollama_url": "http://127.0.0.1:11434", "ollama_model": "local-test"}
    return store, settings, tmp_path


def test_read_only_pilot_uses_one_notice_and_never_calls_model_or_imports(pilot, monkeypatch):
    store, settings, tmp_path = pilot
    monkeypatch.setattr(
        app, "OllamaJsonModel", lambda *args: pytest.fail("No debe usarse Ollama en solo lectura."),
    )
    app.run_pilot(store, tmp_path, settings, True)
    with store.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM processed").fetchone()[0] == 0
    assert store.state()["transactions"] == []


def test_full_pilot_persists_only_unapproved_proposals(pilot, monkeypatch):
    store, settings, tmp_path = pilot
    original_client = httpx.Client
    monkeypatch.setattr(
        httpx, "Client",
        lambda **kwargs: original_client(transport=httpx.MockTransport(
            lambda request: httpx.Response(200, json={"models": [{"name": "local-test"}]}),
        )),
    )

    class Model:
        def __init__(self, *args):
            pass

        def complete_json(self, system, user):
            assert 'devuelve {"events":[]}' in system
            return {"events": [{
                "merchant": "Tienda", "account": "Tarjeta A", "amount_text": "$ 1.234,56",
                "currency": "COP", "date_text": "", "category": "Compras",
                "kind": "purchase", "savings": False,
            }]}

    monkeypatch.setattr(app, "OllamaJsonModel", Model)
    app.run_pilot(store, tmp_path, settings, False)
    state = store.state()
    assert len(state["transactions"]) == 1
    row = state["transactions"][0]
    assert row["amount_minor"] == 123456
    assert row["day"] == "2026-02-28"
    assert row["decision"] is None
    assert state["coverage"][0]["status"] == "partial"
    store.decide(row["id"], "personal")
    app.run_pilot(store, tmp_path, settings, False)
    assert len(store.state()["transactions"]) == 1
    assert store.state()["transactions"][0]["decision"] == "personal"


def test_missing_model_stops_before_opening_mail(pilot, monkeypatch):
    store, settings, tmp_path = pilot
    original_client = httpx.Client
    monkeypatch.setattr(
        httpx, "Client",
        lambda **kwargs: original_client(transport=httpx.MockTransport(
            lambda request: httpx.Response(200, json={"models": []}),
        )),
    )
    monkeypatch.setattr(app, "open_source", lambda *args: pytest.fail("No debe abrirse el correo."))
    with pytest.raises(app.LocalModelError, match="no está instalado"):
        app.run_pilot(store, tmp_path, settings, False)


def _replace_header(raw: str, name: str, value: str | None) -> str:
    lines = []
    for line in raw.split("\n"):
        if line.startswith(name + ":"):
            if value is None:
                continue
            line = f"{name}: {value}"
        lines.append(line)
    return "\n".join(lines)


@pytest.mark.parametrize("raw,error", [
    ("", "ausente o demasiado grande"),
    ("x" * 3_000_000, "ausente o demasiado grande"),
    (_replace_header(source(), "Received", None), "Falta la fecha de recepcion"),
    (_replace_header(source(), "Received", "from x by y; ayer"), "Fecha RFC no reconocida"),
])
def test_a_source_with_missing_or_invalid_headers_stops(raw, error):
    with pytest.raises(OutlookError, match=error):
        parse_source(raw, CANDIDATE, "outlook.live.com")


BODY = "Compraste en Tienda $ 1.234,56."


@pytest.mark.parametrize("raw,error", [
    (_replace_header(source(), "Subject", ""), "Asunto ausente o no valido"),
    (_replace_header(source(), "Subject", "x" * 301), "Asunto ausente o no valido"),
    (source().replace(BODY, "   ", 1), "Texto del aviso vacio o demasiado largo"),
    (source().replace(BODY, "x " * 20_001, 1), "Texto del aviso vacio o demasiado largo"),
])
def test_a_source_with_an_empty_or_too_long_subject_or_text_stops(raw, error):
    with pytest.raises(OutlookError, match=error):
        parse_source(raw, CANDIDATE, "outlook.live.com")


def test_a_source_without_a_text_body_or_with_broken_text_stops():
    message = EmailMessage()
    for name, value in (
        ("Received", "from a by b; Sun, 01 Mar 2026 02:15:00 +0000"), ("From", "avisos@example.test"),
        ("Date", "Sat, 28 Feb 2026 21:14:00 -0500"), ("Message-ID", "<x@example.test>"), ("Subject", "Compra Tienda"),
    ):
        message[name] = value
    only_attachment = message.as_string() + "\n"
    message.add_attachment(b"%PDF", maintype="application", subtype="pdf", filename="x.pdf")
    with pytest.raises(OutlookError, match="No hay cuerpo de texto"):
        parse_source(message.as_string(), CANDIDATE, "outlook.live.com")
    broken = only_attachment.replace("Subject: Compra Tienda", "Subject: Compra Tienda\nContent-Type: text/plain; charset=desconocido\n")
    with pytest.raises(OutlookError, match="decodificar"):
        parse_source(broken + "hola\n", CANDIDATE, "outlook.live.com")


def test_a_source_with_mime_defects_stops():
    raw = source().replace("boundary=", "boundary=X", 1)
    with pytest.raises(OutlookError, match="defectuoso"):
        parse_source(raw, CANDIDATE, "outlook.live.com")


def test_a_text_body_whose_base64_is_broken_stops():
    raw = source().replace("Content-Transfer-Encoding: 7bit", "Content-Transfer-Encoding: base64", 1)
    raw = raw.replace("Compraste en Tienda $ 1.234,56.", "Q29tcHJhc3Rl=IGVu", 1)
    with pytest.raises(OutlookError, match="Cuerpo MIME defectuoso"):
        parse_source(raw, CANDIDATE, "outlook.live.com")


def test_a_message_id_with_anything_around_the_id_is_refused():
    # A comment before the id is valid RFC 5322, so the parser accepts it; the agent does not.
    with pytest.raises(OutlookError, match="Message-ID no valido"):
        parse_source(
            source().replace("Message-ID: <transaction-1@example.test>", "Message-ID: (comentario) <transaction-1@example.test>"),
            CANDIDATE, "outlook.live.com",
        )
