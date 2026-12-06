"""Reading mailboxes and the scheduled close: resuming, queueing, reprocessing and stopping."""

from __future__ import annotations

import io
import json
from argparse import Namespace
from contextlib import nullcontext
from datetime import date, datetime
from types import SimpleNamespace

import pytest

from builders import CARD_NOTICE, OWNERS, FakeExtractionModel
from monthly_close import main as app
from monthly_close.extraction import Mail, extract
from monthly_close.gmail_client import GmailSessionError
from monthly_close.main import due_close_month, months
from monthly_close.outlook import Candidate, OutlookError
from monthly_close.store import Store


def test_scan_resumes_failed_notice_without_rereading_completed_or_losing_decisions(
    tmp_path, preferences, monkeypatch,
):
    store = Store(tmp_path / "resume.sqlite3")
    store.configure(preferences.to_dict())
    reads = []
    fail = [True]

    class Reader:
        client = SimpleNamespace(on_wait=None)

        def __init__(self, *args):
            pass

        def checkpoint_key(self, candidate):
            return candidate.item_id

        def read(self, candidate):
            reads.append(candidate.item_id)
            if candidate.item_id == "second" and fail[0]:
                raise OutlookError("Fallo de prueba.")
            return Mail(candidate.item_id, preferences.approved_senders[0], "Tienda",
                        "2026-02-15T12:00:00Z", "Tienda $ 1.234,56")

        def walk_folders(self, limit, visit):
            for identity in ["first", "second"]:
                visit(Candidate(identity, preferences.approved_senders[0], "Tienda"))
            return []

    monkeypatch.setattr(app, "open_source", lambda *args: nullcontext(Reader()))
    monkeypatch.setattr(app, "OllamaJsonModel", lambda *args: FakeExtractionModel())
    monkeypatch.setattr(app, "require_model", lambda settings: None)
    settings = {"folder_scan_verified": True,
                "ollama_url": "http://127.0.0.1:11434", "ollama_model": "test", "max_messages": 10}
    args = (store, tmp_path, settings, preferences, date(2026, 2, 1), date(2026, 3, 1))
    with pytest.raises(OutlookError, match="Fallo de prueba"):
        app.scan(*args)
    row = store.state()["transactions"][0]
    store.decide(row["id"], "family")
    with store.connect() as db:
        assert [r["status"] for r in db.execute(
            "SELECT status FROM scan_progress ORDER BY item",
        )] == ["complete", "pending"]
    fail[0] = False
    app.scan(*args)
    assert reads == ["first", "second", "second"]
    assert next(t for t in store.state()["transactions"] if t["id"] == row["id"])["decision"] == "family"
    with store.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM scan_progress").fetchone()[0] == 0


def test_scan_queues_invalid_evidence_continues_and_retries_without_losing_decisions(
    tmp_path, preferences, monkeypatch, capsys,
):
    store = Store(tmp_path / "evidence-queue.sqlite3")
    store.configure(preferences.to_dict())
    reads = []
    invalid = [True]

    class Reader:
        active_folder = ("dinero", "banco")
        client = SimpleNamespace(on_wait=None)

        def __init__(self, *args):
            pass

        def checkpoint_key(self, candidate):
            return candidate.item_id

        def read(self, candidate):
            reads.append(candidate.item_id)
            return Mail(candidate.item_id, preferences.approved_senders[0],
                        "<img src=x> Aviso", "2026-02-15T12:00:00Z",
                        "Tienda $ 1.234,56 CUERPO_PRIVADO")

        def walk_folders(self, limit, visit):
            for identity in ["bad", "good"]:
                visit(Candidate(identity, preferences.approved_senders[0], "Aviso"))
            return []

    def extraction(mail, prefs, model, own_accounts=None, known_credits=None, card_accounts=None, other_cards=frozenset(), own_cards=frozenset()):
        chosen = FakeExtractionModel(merchant="Inventado") if mail.id == "bad" and invalid[0] else FakeExtractionModel()
        return extract(mail, prefs, chosen)

    monkeypatch.setattr(app, "open_source", lambda *args: nullcontext(Reader()))
    monkeypatch.setattr(app, "extract", extraction)
    monkeypatch.setattr(app, "OllamaJsonModel", lambda *args: FakeExtractionModel())
    monkeypatch.setattr(app, "require_model", lambda settings: None)
    settings = {"folder_scan_verified": True,
                "ollama_url": "http://127.0.0.1:11434", "ollama_model": "test", "max_messages": 10}
    args = (store, tmp_path, settings, preferences, date(2026, 2, 1), date(2026, 3, 1))
    app.scan(*args)
    state = store.state()
    assert len(state["transactions"]) == 1
    assert not store.seen("bad")
    failure = state["extraction_failures"][0]
    assert failure["folder"] == "dinero / banco"
    assert failure["field"] == "merchant"
    assert "CUERPO_PRIVADO" not in json.dumps(state)
    assert "Inventado" not in json.dumps(state)
    output = capsys.readouterr().out
    assert "Aviso" in output
    assert "1 aviso(s) sin extraer" in output
    assert "CUERPO_PRIVADO" not in output
    assert "Avisos sin extraer: 1" in store.summary("2026-02")
    with pytest.raises(ValueError, match="pendientes de extraccion"):
        store.coverage("2026-02", "reviewed", "Revisado")
    row = state["transactions"][0]
    store.decide(row["id"], "family")
    app.scan(*args)
    assert len(store.state()["extraction_failures"]) == 1
    invalid[0] = False
    app.scan(*args)
    assert store.state()["extraction_failures"] == []
    assert store.seen("bad")
    assert len(store.state()["transactions"]) == 2
    assert next(t for t in store.state()["transactions"] if t["id"] == row["id"])["decision"] == "family"
    store.coverage("2026-02", "reviewed", "Revisado")
    assert store.state()["coverage"][0]["status"] == "reviewed"


def test_extraction_failure_invalidates_review_and_empty_import_resolves_queue(
    tmp_path, preferences,
):
    store = Store(tmp_path / "failure.sqlite3")
    store.configure(preferences.to_dict())
    store.coverage("2026-02", "reviewed", "Revisado")
    store.record_extraction_failure(
        "message", preferences.approved_senders[0], "Aviso", "2026-02-15T12:00:00Z",
        "2026-02-15", "dinero / banco", "amount_text",
    )
    assert Store(store.path).state()["coverage"][0]["status"] == "partial"
    assert Store(store.path).state()["extraction_failures"][0]["message_id"] == "message"
    store.import_message("message", [])
    assert store.seen("message")
    assert store.state()["extraction_failures"] == []


@pytest.mark.parametrize("error", [
    ValueError("Cuenta no autorizada"),
    ValueError("Dos movimientos indistinguibles"),
    OutlookError("Seleccion ambigua"),
])
def test_scan_does_not_continue_after_other_failures(tmp_path, preferences, monkeypatch, error):
    store = Store(tmp_path / "fatal.sqlite3")
    store.configure(preferences.to_dict())
    reads = []

    class Reader:
        client = SimpleNamespace(on_wait=None)

        def __init__(self, *args):
            pass

        def checkpoint_key(self, candidate):
            return candidate.item_id

        def read(self, candidate):
            reads.append(candidate.item_id)
            return Mail(candidate.item_id, preferences.approved_senders[0], "Aviso",
                        "2026-02-15T12:00:00Z", "Tienda $ 1.234,56")

        def walk_folders(self, limit, visit):
            for identity in ["first", "second"]:
                visit(Candidate(identity, preferences.approved_senders[0], "Aviso"))

    def fail(*args, **kwargs):
        raise error

    monkeypatch.setattr(app, "open_source", lambda *args: nullcontext(Reader()))
    monkeypatch.setattr(app, "extract", fail)
    monkeypatch.setattr(app, "OllamaJsonModel", lambda *args: FakeExtractionModel())
    monkeypatch.setattr(app, "require_model", lambda settings: None)
    settings = {"folder_scan_verified": True,
                "ollama_url": "http://127.0.0.1:11434", "ollama_model": "test", "max_messages": 10}
    with pytest.raises(type(error), match=str(error)):
        app.scan(store, tmp_path, settings, preferences, date(2026, 2, 1), date(2026, 3, 1))
    assert reads == ["first"]
    assert store.state()["extraction_failures"] == []
    assert not store.seen("first")


CARD_BODY = "Bancolombia: Compraste COP1.234,56 en TIENDA FICTICIA con tu T.Cred *4321, el 15/02/2026 a las 10:15."


def card_reader(preferences, identities, reads):
    class Reader:
        client = SimpleNamespace(on_wait=None)

        def checkpoint_key(self, candidate):
            return candidate.item_id

        def read(self, candidate):
            reads.append(candidate.item_id)
            return Mail(candidate.item_id, preferences.approved_senders[0], "Alertas",
                        "2026-02-15T15:00:00Z", CARD_BODY)

        def walk_folders(self, limit, visit):
            for identity in identities:
                visit(Candidate(identity, preferences.approved_senders[0], "Alertas"))
            return []

    return Reader()


def test_fill_cards_reads_the_card_of_notices_already_imported_without_the_model(
    tmp_path, preferences, monkeypatch, capsys,
):
    store = Store(tmp_path / "fill.sqlite3")
    store.configure(preferences.to_dict())
    old = {"id": "old-purchase", "message_id": "imported", "day": "2026-02-15", "merchant": "TIENDA FICTICIA",
           "account": "Tarjeta A", "amount_minor": 123456, "currency": "COP", "category": "Compras",
           "kind": "purchase", "decision": None, "reason": "Importado antes de guardar la tarjeta."}
    store.import_message("imported", [old])  # imported when notices kept no card digits
    store.decide("old-purchase", "family")
    reads = []

    def no_model(*args):
        raise AssertionError("Completar tarjetas nunca usa Ollama.")

    monkeypatch.setattr(app, "open_source", lambda *args: nullcontext(card_reader(preferences, ["imported", "new"], reads)))
    monkeypatch.setattr(app, "OllamaJsonModel", no_model)
    monkeypatch.setattr(app, "require_model", no_model)
    settings = {"folder_scan_verified": True, "max_messages": 10}
    args = (store, tmp_path, settings, preferences, date(2026, 2, 1), date(2026, 3, 1))

    app.scan(*args, fill_cards=True)

    [row] = store.state()["transactions"]
    assert (row["card_suffix"], row["decision"], row["amount_minor"]) == ("4321", "family", 123456)
    assert not store.seen("new")  # it only completes; nothing new is imported
    assert store.state()["coverage"] == []
    assert "1 movimiento recibio el numero de su tarjeta" in capsys.readouterr().out
    with store.connect() as db:
        assert [tuple(row) for row in db.execute(
            "SELECT target, value FROM audit WHERE action='card-from-notice'",
        )] == [("old-purchase", "*4321")]
    app.scan(*args, fill_cards=True)  # repeating changes nothing
    with store.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM audit WHERE action='card-from-notice'").fetchone()[0] == 1


def test_a_notice_card_never_replaces_a_number_or_marks_income_or_card_payments(tmp_path, preferences):
    store = Store(tmp_path / "fill-rules.sqlite3")
    base = {"message_id": "m", "day": "2026-02-15", "merchant": "TIENDA", "account": "Tarjeta A",
            "amount_minor": 100, "currency": "COP", "category": "Compras", "decision": None, "reason": "x"}
    store.import_message("m", [
        {**base, "id": "purchase", "kind": "purchase"},
        {**base, "id": "known", "kind": "purchase", "amount_minor": 200, "card_suffix": "9999"},
        {**base, "id": "income", "kind": "income", "amount_minor": 300, "category": "Otros ingresos"},
        {**base, "id": "payment", "kind": "card_payment", "amount_minor": 400, "decision": "exclude"},
    ])
    assert store.fill_notice_cards("m", "4321") == 1
    cards = {row["id"]: row["card_suffix"] for row in store.state()["transactions"]}
    assert cards == {"purchase": "4321", "known": "9999", "income": None, "payment": None}


@pytest.mark.parametrize("flags", [{"incremental": True}, {"read_only": True}, {"reprocess_empty": True}])
def test_fill_cards_is_its_own_explicit_range_run(tmp_path, preferences, flags):
    store = Store(tmp_path / "fill-flags.sqlite3")
    store.configure(preferences.to_dict())
    with pytest.raises(ValueError, match="tarjetas"):
        app.scan(store, tmp_path, {"folder_scan_verified": True}, preferences,
                 date(2026, 2, 1), date(2026, 3, 1), fill_cards=True, **flags)


def test_reprocess_replaces_card_payments_guessed_by_the_model(tmp_path, preferences, mail):
    store = Store(tmp_path / "legacy.sqlite3")
    store.configure(preferences.to_dict())
    guessed = [
        {**extract(mail, preferences, FakeExtractionModel(kind="card_payment"))[0], "id": name, "account": name}
        for name in ("Tarjeta A", "Cuenta B")
    ]
    store.import_message(mail.id, guessed)
    assert store.processed_without_events(mail.id)
    source = Mail(mail.id, mail.sender, "Alertas", mail.received, CARD_NOTICE)
    store.import_message(mail.id, extract(source, preferences, FakeExtractionModel()), reprocess=True)
    rows = store.state()["transactions"]
    assert [(row["merchant"], row["category"]) for row in rows] == [
        ("tarjeta de credito *8243", "Pago de tarjeta"),
    ]
    assert not store.processed_without_events(mail.id)


def test_reprocess_only_adds_to_notices_that_left_no_movement(tmp_path, preferences, mail):
    store = Store(tmp_path / "reprocess.sqlite3")
    store.configure(preferences.to_dict())
    events = extract(mail, preferences, FakeExtractionModel(kind="income"))
    store.import_message(mail.id, [])
    assert store.processed_without_events(mail.id)
    store.import_message(mail.id, events)
    assert store.state()["transactions"] == []
    store.import_message(mail.id, events, reprocess=True)
    assert len(store.state()["transactions"]) == 1
    assert not store.processed_without_events(mail.id)
    other = [{**events[0], "id": "other"}]
    store.import_message(mail.id, other, reprocess=True)
    assert len(store.state()["transactions"]) == 1


@pytest.mark.parametrize(("stamp", "zone", "last_closed", "expected"), [
    # On time: the last local day from 22:00, with leap years and daylight saving time.
    ("2026-02-28T22:00:00-05:00", "America/Bogota", "2026-01", "2026-02"),
    ("2028-02-29T23:59:00-05:00", "America/Bogota", "2028-01", "2028-02"),
    ("2026-04-30T22:00:00+02:00", "Europe/Madrid", "2026-03", "2026-04"),
    ("2026-03-31T22:00:00+02:00", "Europe/Madrid", "2026-02", "2026-03"),
    # Before the closing moment the previous month is the one due, and it is closed.
    ("2026-03-30T22:00:00+02:00", "Europe/Madrid", "2026-02", None),
    ("2026-02-28T21:59:00-05:00", "America/Bogota", "2026-01", None),
    # The computer was off at the closing hour: the next run closes the month that ended.
    ("2026-03-01T08:00:00-05:00", "America/Bogota", "2026-01", "2026-02"),
    ("2026-03-05T19:00:00-05:00", "America/Bogota", "2026-01", "2026-02"),
    # Never closed before: the most recent month that ended.
    ("2026-03-05T19:00:00-05:00", "America/Bogota", None, "2026-02"),
    # A month already closed is never closed again.
    ("2026-02-28T23:00:00-05:00", "America/Bogota", "2026-02", None),
    # UTC already in March, but still February 28 at 22:30 in Bogota.
    ("2026-03-01T03:30:00+00:00", "America/Bogota", "2026-01", "2026-02"),
])
def test_due_month_follows_the_local_close_and_catches_up_after_a_missed_run(stamp, zone, last_closed, expected):
    assert due_close_month(datetime.fromisoformat(stamp), zone, last_closed) == expected


def test_due_month_needs_an_aware_clock():
    with pytest.raises(ValueError, match="zona horaria"):
        due_close_month(datetime(2026, 2, 28, 22), "America/Bogota", None)


def test_historical_months_include_missing_months():
    assert months(date(2026, 1, 1), date(2026, 4, 1)) == ["2026-01", "2026-02", "2026-03"]


def test_scheduled_without_a_pending_close_does_not_read_runtime_or_the_mailbox(tmp_path, preferences, monkeypatch):
    store = Store(tmp_path / "close.sqlite3")
    store.configure(preferences.to_dict())
    store.record_close("2026-02")

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 3, 30, 22, tzinfo=tz)

    monkeypatch.setattr(app, "datetime", Clock)
    monkeypatch.setattr(app, "runtime", lambda path: pytest.fail("No debe leer configuracion tecnica."))
    app.run(Namespace(data_dir=tmp_path, command="scheduled"))
    assert not (tmp_path / "last-close.txt").exists()


def test_scheduled_close_persists_self_contained_summary(tmp_path, preferences, monkeypatch):
    store = Store(tmp_path / "close.sqlite3")
    store.configure(preferences.to_dict())
    scanned = []

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2028, 2, 29, 22, tzinfo=tz)

    monkeypatch.setattr(app, "datetime", Clock)
    monkeypatch.setattr(app, "runtime", lambda path: {})
    monkeypatch.setattr(app, "scan", lambda *args, **kwargs: scanned.append(args + (kwargs,)))
    monkeypatch.setattr(app, "run_complements", lambda *args: None)
    app.run(Namespace(data_dir=tmp_path, command="scheduled"))
    # The close reads only what changed since the previous run and may ask for a Gmail sign-in.
    assert scanned[0][-3:] == (
        date(2028, 2, 1), date(2028, 3, 1), {"incremental": True, "relogin_minutes": app.RELOGIN_MINUTES},
    )
    assert "Cierre 2028-02" in (tmp_path / "last-close.txt").read_text(encoding="utf-8")
    assert store.last_close() == "2028-02"
    # Running again the same night finds nothing pending.
    app.run(Namespace(data_dir=tmp_path, command="scheduled"))
    assert len(scanned) == 1


def test_a_failed_scheduled_close_is_not_recorded_and_runs_again(tmp_path, preferences, monkeypatch):
    store = Store(tmp_path / "close.sqlite3")
    store.configure(preferences.to_dict())

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2028, 3, 1, 9, tzinfo=tz)  # the morning after a missed close

    def expired(*args, **kwargs):
        raise GmailSessionError("Nadie inicio sesion en Google a tiempo; la sesion sigue vencida.")

    monkeypatch.setattr(app, "datetime", Clock)
    monkeypatch.setattr(app, "runtime", lambda path: {})
    monkeypatch.setattr(app, "scan", expired)
    with pytest.raises(GmailSessionError):
        app.run(Namespace(data_dir=tmp_path, command="scheduled"))
    assert store.last_close() is None and not (tmp_path / "last-close.txt").exists()


def test_progress_bar_follows_notice_dates_and_stays_silent_off_a_terminal():
    class Terminal(io.StringIO):
        def isatty(self):
            return True

    screen = Terminal()
    progress = app.Progress(date(2026, 1, 1), date(2026, 11, 1), stream=screen)
    progress.update(("dinero", "bancolombia"), date(2026, 11, 20), counted=False)
    assert "]   0% | dinero / bancolombia | 2026-11-01 | 0 avisos" in screen.getvalue()
    progress.update(("dinero", "bancolombia"), date(2026, 6, 2))
    assert "[############............]  50% | dinero / bancolombia | 2026-06-02 | 1 avisos" in screen.getvalue()
    progress.update(("dinero", "bancolombia"), date(2025, 12, 30), counted=False)
    assert "[########################] 100%" in screen.getvalue()
    progress.clear()
    assert screen.getvalue().endswith(" \r")

    piped = io.StringIO()
    quiet = app.Progress(date(2026, 1, 1), date(2026, 11, 1), stream=piped)
    quiet.update(("dinero",), date(2026, 6, 2))
    quiet.listing("Gmail", 1, 2)
    quiet.clear()
    assert piped.getvalue() == ""


def test_one_bar_covers_the_whole_run_and_never_goes_back():
    """Two mailboxes share the bar: Outlook by folders, Gmail half list and half notices."""
    class Terminal(io.StringIO):
        def isatty(self):
            return True

    screen = Terminal()
    progress = app.Progress(date(2026, 1, 1), date(2026, 11, 1), stream=screen, oldest_first=True, mailboxes=2)
    bar = lambda: screen.getvalue().rsplit(chr(13), 1)[-1]  # noqa: E731

    progress.mailbox(0, "titular1")
    progress.folder(("Dinero",), 2, 4)
    assert bar().startswith("[###.....................]  12% | titular1 · Dinero | Carpeta 2/4")
    progress.update(("Dinero",), date(2026, 11, 1))  # the second folder read to the end
    assert bar().startswith("[######..................]  25% | titular1 · Dinero | 2026-11-01 | 1 avisos")
    progress.folder(("Spam",), 3, 4)
    progress.update(("Spam",), date(2026, 1, 1))  # an older notice never moves the bar back
    assert "25%" in bar()

    progress.mailbox(1, "titular2")
    progress.listing("Gmail", 6, 12)
    assert bar().startswith("[###############.........]  62% | titular2 · Gmail | Revisando lista: 6/12 mensajes")
    progress.listing("Gmail", 12, 12)
    progress.update(("Gmail",), date(2026, 11, 1))
    assert bar().startswith("[########################] 100% | titular2 · Gmail | 2026-11-01")


def test_an_expired_session_stops_before_recording_coverage(tmp_path, preferences, monkeypatch):
    store = Store(tmp_path / "coverage.sqlite3")
    store.configure(preferences.to_dict())

    def expired(*args):
        raise GmailSessionError("Sesion de Google vencida.")

    monkeypatch.setattr(app, "check_sessions", expired)
    monkeypatch.setattr(app, "require_model", lambda settings: None)
    monkeypatch.setattr(app, "open_source", lambda *args: pytest.fail("No debe abrir el buzón."))
    with pytest.raises(GmailSessionError):
        app.scan(store, tmp_path, {"folder_scan_verified": True}, preferences, date(2026, 2, 1), date(2026, 3, 1))
    with store.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM coverage").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM audit WHERE action='coverage'").fetchone()[0] == 0


# ---------------------------------------------------------------- every command of the launcher


RUNTIME = {
    "ollama_url": "http://127.0.0.1:11434", "ollama_model": "local-test",
    "graph_client_id": "11111111-2222-3333-4444-555555555555", "max_messages": 50, "folder_scan_verified": True,
}


@pytest.mark.parametrize("content,error", [
    (None, "Copia config"),
    ("[]", "Configuracion de ejecucion invalida"),
    (json.dumps({**RUNTIME, "ollama_model": " "}), "Configura ollama_model"),
])
def test_an_invalid_runtime_configuration_stops(tmp_path, content, error):
    if content is not None:
        (tmp_path / "runtime.json").write_text(content, encoding="utf-8")
    with pytest.raises(ValueError, match=error):
        app.runtime(tmp_path)


def command(tmp_path, name, **options):
    values = {
        "data_dir": tmp_path, "command": name, "port": 0, "lan": False, "owner": None, "suffix": None,
        "source_category": None, "target_category": None, "read_only": False, "start": None, "end": None,
        "reprocess_empty": False, "month": None, "fill_cards": False,
    }
    return Namespace(**{**values, **options})


@pytest.fixture
def configured_dir(tmp_path, preferences):
    Store(tmp_path / "close.sqlite3").configure(preferences.to_dict())
    household = [{"name": name} for name in OWNERS.values()]
    (tmp_path / "runtime.json").write_text(json.dumps({**RUNTIME, "owners": household}), encoding="utf-8")
    return tmp_path


def test_serve_opens_the_panel_even_without_a_valid_runtime(tmp_path, monkeypatch, capsys):
    served = []

    class Server:
        server_port = 8766
        RequestHandlerClass = object

        def serve_forever(self):
            served.append("serving")

        def server_close(self):
            served.append("closed")

    monkeypatch.setattr(app, "create_server", lambda store, port, model: served.append(model) or Server())
    app.run(command(tmp_path, "serve"))
    assert served == [None, "serving", "closed"]
    assert "Panel local: http://127.0.0.1:8766" in capsys.readouterr().out


def test_serve_with_the_network_also_stops_the_network_server(configured_dir, monkeypatch):
    stopped = []

    class Server:
        server_port = 8766
        RequestHandlerClass = object

        def serve_forever(self):
            pass

        def server_close(self):
            stopped.append("local")

    class Network:
        def shutdown(self):
            stopped.append("network-shutdown")

        def server_close(self):
            stopped.append("network-close")

    monkeypatch.setattr(app, "create_server", lambda store, port, model: Server())
    monkeypatch.setattr(app, "LanAccess", lambda panel, announce: SimpleNamespace(serve=lambda handler: Network()))
    monkeypatch.setattr(app, "start_in_background", lambda server: stopped.append("started"))
    app.run(command(configured_dir, "serve", lan=True))
    assert stopped == ["started", "local", "network-shutdown", "network-close"]


@pytest.mark.parametrize("name,options,error", [
    ("merge-category", {}, "--from y --to"),
    ("payroll-deduction", {"owner": "titular1"}, "--owner y --suffix"),
    ("owner-account", {"suffix": "1234"}, "--owner y --suffix"),
])
def test_commands_without_their_options_stop(configured_dir, name, options, error):
    with pytest.raises(ValueError, match=error):
        app.run(command(configured_dir, name, **options))


def test_the_maintenance_commands_report_what_they_changed(configured_dir, capsys, categories):
    app.run(command(configured_dir, "merge-category", source_category=categories[0], target_category=categories[1]))
    app.run(command(configured_dir, "payroll-deduction", owner="titular1", suffix="4444"))
    app.run(command(configured_dir, "owner-account", owner="titular2", suffix="1234"))
    output = capsys.readouterr().out
    assert f"Categoria «{categories[0]}» unida a «{categories[1]}»: 0 movimientos" in output
    assert "Credito *4444 descontado por nomina de titular1" in output
    assert "Cuenta *1234 asignada a titular2" in output


def test_pilot_and_check_config_use_the_runtime(configured_dir, monkeypatch, capsys):
    piloted = []
    monkeypatch.setattr(app, "run_pilot", lambda store, data, settings, read_only: piloted.append(read_only))
    app.run(command(configured_dir, "pilot", read_only=True))
    assert piloted == [True]
    app.run(command(configured_dir, "check-config"))
    assert "Paso 0, remitentes y configuracion presentes" in capsys.readouterr().out
    (configured_dir / "runtime.json").write_text(json.dumps({**RUNTIME, "folder_scan_verified": False}), encoding="utf-8")
    with pytest.raises(ValueError, match="recorrido de carpetas verificado"):
        app.run(command(configured_dir, "check-config"))


def test_scan_reads_the_requested_range_and_then_the_complements(configured_dir, monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(app, "scan", lambda *args, **kwargs: calls.append((args[-2:], kwargs)))
    monkeypatch.setattr(app, "run_complements", lambda *args: calls.append("complements"))
    app.run(command(configured_dir, "scan", start="2026-01-01", end="2026-02-01"))
    assert calls[0] == ((date(2026, 1, 1), date(2026, 2, 1)),
                        {"read_only": False, "reprocess_empty": False, "incremental": False,
                         "relogin_minutes": app.RELOGIN_MINUTES, "fill_cards": False})
    assert calls[1] == "complements" and "Importacion terminada" in capsys.readouterr().out
    calls.clear()
    app.run(command(configured_dir, "scan", read_only=True))
    assert calls[0][1]["read_only"] is True and "complements" not in calls
    calls.clear()
    # Filling cards reads the range again and imports nothing, statements included.
    app.run(command(configured_dir, "scan", start="2026-11-01", end="2026-12-08", fill_cards=True))
    assert calls[0][1]["fill_cards"] is True and calls[0][1]["incremental"] is False
    assert "complements" not in calls and "no se importo nada" in capsys.readouterr().out
    with pytest.raises(ValueError, match="el rango debe contener dias"):
        app.run(command(configured_dir, "scan", start="2026-02-01", end="2026-02-01"))
    calls.clear()
    app.run(command(configured_dir, "scan"))
    assert calls[0][1]["incremental"] is True


@pytest.mark.parametrize("arguments,error", [
    (["summary", "--reprocess-empty"], "--reprocess-empty"),
    (["scan", "--fill-cards"], "--fill-cards"),
    (["scan", "--fill-cards", "--start", "2026-11-01", "--end", "2026-12-08", "--read-only"], "--fill-cards"),
    (["scan", "--mailbox", "titular2"], "--mailbox"),
    (["summary", "--read-only"], "--read-only"),
    (["scan", "--lan"], "--lan"),
])
def test_the_command_line_refuses_options_that_do_not_apply(monkeypatch, capsys, arguments, error):
    monkeypatch.setattr("sys.argv", ["monthly-close", *arguments])
    with pytest.raises(SystemExit):
        app.main()
    assert error in capsys.readouterr().err


def test_an_interrupted_command_exits_with_130(monkeypatch, tmp_path, capsys):
    def interrupted(args):
        raise KeyboardInterrupt
    monkeypatch.setattr(app, "run", interrupted)
    with pytest.raises(SystemExit) as stop:
        app._run_reporting(command(tmp_path, "scan"))
    assert stop.value.code == 130 and "Detenido por el usuario." in capsys.readouterr().err


@pytest.mark.parametrize("settings,approved,start,end,error", [
    ({**RUNTIME, "folder_scan_verified": False}, True, date(2026, 1, 1), date(2026, 2, 1), "no verificado"),
    (RUNTIME, False, date(2026, 1, 1), date(2026, 2, 1), "Aprueba primero los remitentes"),
    (RUNTIME, True, date(2026, 2, 1), date(2026, 2, 1), "anterior al fin"),
])
def test_scan_checks_its_settings_before_opening_a_mailbox(
    tmp_path, preferences, monkeypatch, settings, approved, start, end, error,
):
    from dataclasses import replace

    store = Store(tmp_path / "close.sqlite3")
    store.configure(preferences.to_dict())
    monkeypatch.setattr(app, "open_mailboxes", lambda *a, **k: pytest.fail("Mailbox opened"), raising=False)
    prefs = preferences if approved else replace(preferences, approved_senders=[])
    with pytest.raises(ValueError, match=error):
        app.scan(store, tmp_path, settings, prefs, start, end)


# ---------------------------------------------------------------- what each visited notice does


SCAN_SETTINGS = {"folder_scan_verified": True, "ollama_url": "http://127.0.0.1:11434",
                 "ollama_model": "test", "max_messages": 10}


class VisitReader:
    """A reader whose notices arrive on the given days; it records what was read."""

    active_folder = ("dinero",)

    def __init__(self, sender: str, days: dict[str, str]) -> None:
        self.client = SimpleNamespace(on_wait=None)
        self.sender, self.days, self.reads = sender, days, []
        self._received = {identity: f"{day}T12:00:00Z" for identity, day in days.items()}

    def checkpoint_key(self, candidate):
        return candidate.item_id

    def read(self, candidate):
        self.reads.append(candidate.item_id)
        mail_id = candidate.item_id.split("#")[0]  # two listings may be the same notice
        return Mail(mail_id, self.sender, "Tienda", f"{self.days[candidate.item_id]}T12:00:00Z", "Tienda $ 1.234,56")

    def visit_all(self, visit):
        self.client.on_wait(5)  # Graph asked to wait once
        for identity in self.days:
            visit(Candidate(identity, self.sender, "Tienda"))
        return []

    def walk_folders(self, limit, visit, **options):
        return self.visit_all(visit)

    def walk_changes(self, state, since, limit, visit, save):
        return self.visit_all(visit)


def test_late_repeated_and_already_finished_notices_are_not_imported_twice(tmp_path, preferences, monkeypatch, capsys):
    store = Store(tmp_path / "close.sqlite3")
    store.configure(preferences.to_dict())
    sender = preferences.approved_senders[0]
    reader = VisitReader(sender, {"done": "2026-02-10", "late": "2026-03-05", "bad": "2026-02-11", "bad#2": "2026-02-11"})
    monkeypatch.setattr(app, "open_source", lambda *args: nullcontext(reader))
    monkeypatch.setattr(app, "OllamaJsonModel", lambda *args: FakeExtractionModel(merchant="Inventado"))
    monkeypatch.setattr(app, "require_model", lambda settings: None)
    original = store.scan_status
    monkeypatch.setattr(store, "scan_status", lambda scope, item: "complete" if item == "done" else original(scope, item))
    app.scan(store, tmp_path, SCAN_SETTINGS, preferences, date(2026, 2, 1), date(2026, 3, 1))
    # The finished notice is skipped, the late one is not imported, and the second listing
    # of a notice queued for review in this run is not read into the model again.
    assert reader.reads == ["late", "bad", "bad#2"]
    assert store.state()["transactions"] == [] and len(store.state()["extraction_failures"]) == 1
    assert "pidio esperar o fallo un momento; se reintenta en 5 s." in capsys.readouterr().out


def test_an_incremental_scan_marks_notices_before_the_start_as_done(tmp_path, preferences, monkeypatch):
    store = Store(tmp_path / "close.sqlite3")
    store.configure(preferences.to_dict())
    reader = VisitReader(preferences.approved_senders[0], {"old": "2025-12-20"})
    monkeypatch.setattr(app, "open_source", lambda *args: nullcontext(reader))
    model = FakeExtractionModel()
    monkeypatch.setattr(app, "OllamaJsonModel", lambda *args: model)
    monkeypatch.setattr(app, "require_model", lambda settings: None)
    app.scan(store, tmp_path, SCAN_SETTINGS, preferences, date(2026, 1, 1), date(2026, 2, 1), incremental=True)
    assert reader.reads == ["old"] and store.state()["transactions"] == [] and model.calls == 0


def test_a_notice_from_an_unapproved_sender_stops_the_scan(tmp_path, preferences, monkeypatch):
    store = Store(tmp_path / "close.sqlite3")
    store.configure(preferences.to_dict())
    reader = VisitReader("otro@example.test", {"x": "2026-02-10"})
    monkeypatch.setattr(app, "open_source", lambda *args: nullcontext(reader))
    monkeypatch.setattr(app, "require_model", lambda settings: None)
    monkeypatch.setattr(app, "OllamaJsonModel", lambda *args: FakeExtractionModel())
    with pytest.raises(OutlookError, match="remitente no autorizado"):
        app.scan(store, tmp_path, SCAN_SETTINGS, preferences, date(2026, 2, 1), date(2026, 3, 1))
    assert reader.reads == []


def test_ollama_must_answer_with_the_configured_model(monkeypatch):
    import httpx

    real_client = httpx.Client
    answers = iter([httpx.ConnectError("refused"), httpx.Response(200, json={"models": [{"name": "otro"}]})])

    def handle(request):
        answer = next(answers)
        if isinstance(answer, Exception):
            raise answer
        return answer
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: real_client(transport=httpx.MockTransport(handle), **kwargs))
    for error in ("Se requiere Ollama activo", "no esta instalado"):
        with pytest.raises(app.LocalModelError, match=error):
            app.require_model(SCAN_SETTINGS)
