"""Reading mailboxes and the scheduled close: resuming, queueing, reprocessing and stopping."""

from __future__ import annotations

import io
import json
import sys
from argparse import Namespace
from contextlib import nullcontext
from datetime import date, datetime
from types import SimpleNamespace

import pytest
import yaml

from builders import CARD_NOTICE, OWNERS, FakeExtractionModel
from monthly_close import main as app
from monthly_close import runtime_config
from monthly_close.extraction import Mail, extract
from monthly_close.gmail_client import GmailSessionError
from monthly_close.main import due_close_month, months
from monthly_close.outlook import Candidate, MalformedNotice, OutlookError
from monthly_close.store import Store
from shared.config import config_path
from shared.local_model import LocalModelError, PromptTooLongError
from tests.local_config import update_close, write_close_settings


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
            for identity in ["first", "second", "third"]:
                visit(Candidate(identity, preferences.approved_senders[0], "Tienda"))
            return []

    monkeypatch.setattr(app, "open_source", lambda *args: nullcontext(Reader()))
    monkeypatch.setattr(app, "OllamaJsonModel", lambda *args: FakeExtractionModel())
    monkeypatch.setattr(app, "require_model", lambda settings: None)
    ledger_reads = []
    monkeypatch.setattr(app.credit_ledger, "load_configs", lambda: ledger_reads.append(1) or [])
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
    # Merchant names only regroup the panel: editing them keeps the resume points.
    app.scan(store, tmp_path, {**settings, "merchant_aliases": {"Tienda": ["TIENDA"]}}, *args[3:])
    assert reads == ["first", "second", "second", "third"]
    assert len(ledger_reads) == 2  # once per run, not once per notice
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
    ledger_reads = []
    monkeypatch.setattr(app.credit_ledger, "load_configs", lambda: ledger_reads.append(1) or [])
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
    with pytest.raises(ValueError, match="pendientes de extracción"):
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


def test_scan_queues_a_notice_too_long_for_the_model_and_continues(
    tmp_path, preferences, monkeypatch, capsys,
):
    store = Store(tmp_path / "too-long.sqlite3")
    store.configure(preferences.to_dict())

    class Reader:
        active_folder = ("dinero",)
        client = SimpleNamespace(on_wait=None)

        def checkpoint_key(self, candidate):
            return candidate.item_id

        def read(self, candidate):
            return Mail(candidate.item_id, preferences.approved_senders[0], "Aviso",
                        "2026-02-15T12:00:00Z", "Tienda $ 1.234,56 CUERPO_PRIVADO")

        def walk_folders(self, limit, visit):
            for identity in ["long", "short"]:
                visit(Candidate(identity, preferences.approved_senders[0], "Aviso"))
            return []

    class RefusingModel(FakeExtractionModel):
        def complete_json(self, system, user):
            raise PromptTooLongError()

    def extraction(mail, prefs, model, *args, **kwargs):
        return extract(mail, prefs, RefusingModel() if mail.id == "long" else FakeExtractionModel())

    monkeypatch.setattr(app, "open_source", lambda *args: nullcontext(Reader()))
    monkeypatch.setattr(app, "extract", extraction)
    monkeypatch.setattr(app, "OllamaJsonModel", lambda *args: FakeExtractionModel())
    monkeypatch.setattr(app, "require_model", lambda settings: None)
    monkeypatch.setattr(app.credit_ledger, "load_configs", lambda: [])
    settings = {"folder_scan_verified": True,
                "ollama_url": "http://127.0.0.1:11434", "ollama_model": "test", "max_messages": 10}
    app.scan(store, tmp_path, settings, preferences, date(2026, 2, 1), date(2026, 3, 1))
    state = store.state()
    assert [failure["field"] for failure in state["extraction_failures"]] == ["length"]
    assert not store.seen("long")
    assert store.seen("short") and len(state["transactions"]) == 1
    output = capsys.readouterr().out
    assert "1 aviso(s) sin extraer" in output
    assert "CUERPO_PRIVADO" not in output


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
    OutlookError("Seleccion ambigua"),
    LocalModelError("Ollama no responde"),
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


def test_reprocess_replaces_card_payments_guessed_by_the_model(tmp_path, preferences, mail):
    store = Store(tmp_path / "legacy.sqlite3")
    store.configure(preferences.to_dict())
    guessed = [
        # As versions that let the model leave card payments out stored them.
        {**extract(mail, preferences, FakeExtractionModel())[0], "id": name, "account": name,
         "kind": "card_payment", "decision": "exclude"}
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
    # On time: day 2 of the next month from 22:00, across years, leap years and daylight saving time.
    ("2026-03-02T22:00:00-05:00", "America/Bogota", "2026-01", "2026-02"),
    ("2028-03-02T23:59:00-05:00", "America/Bogota", "2028-01", "2028-02"),
    ("2027-01-02T22:00:00-05:00", "America/Bogota", "2026-11", "2026-12"),
    ("2026-04-02T22:00:00+02:00", "Europe/Madrid", "2026-02", "2026-03"),
    # Before the closing moment the month before the last one is due, and it is closed:
    # the last day of a month no longer closes it.
    ("2026-02-28T22:00:00-05:00", "America/Bogota", "2026-01", None),
    ("2026-03-01T23:00:00-05:00", "America/Bogota", "2026-01", None),
    ("2026-03-02T21:59:00-05:00", "America/Bogota", "2026-01", None),
    # A missed close of the month before is still caught up before day 2.
    ("2026-03-01T08:00:00-05:00", "America/Bogota", "2025-12", "2026-01"),
    # The computer was off at the closing hour: the next run closes the month that ended.
    ("2026-03-05T19:00:00-05:00", "America/Bogota", "2026-01", "2026-02"),
    # Never closed before: the most recent month whose close is due.
    ("2026-03-05T19:00:00-05:00", "America/Bogota", None, "2026-02"),
    ("2026-03-01T10:00:00-05:00", "America/Bogota", None, "2026-01"),
    # A month already closed is never closed again.
    ("2026-03-02T23:00:00-05:00", "America/Bogota", "2026-02", None),
    # UTC already on March 3, but still March 2 at 22:30 (or 21:30) in Bogota.
    ("2026-03-03T03:30:00+00:00", "America/Bogota", "2026-01", "2026-02"),
    ("2026-03-03T02:30:00+00:00", "America/Bogota", "2026-01", None),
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
    monkeypatch.setattr(app, "runtime", lambda: pytest.fail("No debe leer configuracion tecnica."))
    app.run(Namespace(data_dir=tmp_path, command="scheduled"))
    assert not (tmp_path / "last-close.txt").exists()


def test_scheduled_close_persists_self_contained_summary(tmp_path, preferences, monkeypatch):
    store = Store(tmp_path / "close.sqlite3")
    store.configure(preferences.to_dict())
    scanned = []

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2028, 3, 2, 22, tzinfo=tz)

    monkeypatch.setattr(app, "datetime", Clock)
    monkeypatch.setattr(app, "runtime", lambda: {})
    monkeypatch.setattr(app, "scan", lambda *args, **kwargs: scanned.append(args + (kwargs,)))
    monkeypatch.setattr(app, "run_complements", lambda *args: None)
    app.run(Namespace(data_dir=tmp_path, command="scheduled"))
    # The close reads only what changed since the previous run and may ask for a Gmail sign-in.
    assert scanned[0][-3:] == (
        date(2028, 2, 1), date(2028, 3, 3), {"incremental": True, "relogin_minutes": app.RELOGIN_MINUTES},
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
    monkeypatch.setattr(app, "runtime", lambda: {})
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
    (None, "configuracion.example.yaml"),
    ("[]", "debe ser una sección con claves"),
    ("monthly_close: [1]", "monthly_close debe ser una sección con claves"),
    ("otra: {}", "secciones desconocidas otra"),
    (yaml.safe_dump({"ollama": {"model": " "}, "monthly_close": {}}), "ollama.model"),
])
def test_an_invalid_configuration_stops(content, error):
    if content is not None:
        config_path().parent.mkdir(parents=True, exist_ok=True)
        config_path().write_text(content, encoding="utf-8")
    with pytest.raises(ValueError, match=error):
        app.runtime()


def command(tmp_path, name, **options):
    values = {
        "data_dir": tmp_path, "command": name, "port": 0, "lan": False, "owner": None, "suffix": None,
        "source_category": None, "target_category": None, "read_only": False, "start": None, "end": None,
        "reprocess_empty": False, "month": None,
    }
    return Namespace(**{**values, **options})


@pytest.fixture
def configured_dir(tmp_path, preferences):
    Store(tmp_path / "close.sqlite3").configure(preferences.to_dict())
    household = [{"name": name} for name in OWNERS.values()]
    write_close_settings({**RUNTIME, "owners": household})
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

    monkeypatch.setattr(app, "create_server", lambda store, port, model, aliases: served.append(model) or Server())
    app.run(command(tmp_path, "serve"))
    assert served == [None, "serving", "closed"]
    assert "Panel local: http://127.0.0.1:8766" in capsys.readouterr().out



def test_serve_keeps_the_suggestions_when_only_another_section_is_wrong(configured_dir, monkeypatch):
    update_close(max_messages="muchos")
    served = []

    class Server:
        server_port = 8766
        RequestHandlerClass = object

        def serve_forever(self):
            pass

        def server_close(self):
            pass

    monkeypatch.setattr(app, "create_server", lambda store, port, model, aliases: served.append(model) or Server())
    app.run(command(configured_dir, "serve"))
    assert isinstance(served[0], app.OllamaJsonModel)

def test_serve_gives_the_panel_the_merchant_names_of_the_configuration(configured_dir, monkeypatch):
    update_close(merchant_aliases={"Café X": ["cafe x", " CAFEX "]})
    given = []

    class Server:
        server_port = 8766
        RequestHandlerClass = object

        def serve_forever(self):
            pass

        def server_close(self):
            pass

    monkeypatch.setattr(app, "create_server", lambda store, port, model, aliases: given.append(aliases) or Server())
    app.run(command(configured_dir, "serve"))
    assert given == [{"Café X": ["CAFE X", "CAFEX"]}]


@pytest.mark.parametrize("aliases", [
    [], {"Café": "CAFE"}, {"Café": []}, {" ": ["CAFE"]}, {"Café": [""]}, {"Café": [7]},
    {"Café": ["X" * 81]}, {"Café": ["CAFE"] * 21}, {f"N{index}": ["X"] for index in range(201)},
])
def test_invalid_merchant_names_stop_the_panel(aliases):
    update_close(merchant_aliases=aliases)
    with pytest.raises(ValueError, match="merchant_aliases"):
        runtime_config.load_merchant_aliases()


def test_without_merchant_names_the_ranking_keeps_the_notice_text():
    assert runtime_config.load_merchant_aliases() == {}
    write_close_settings(RUNTIME)
    assert runtime_config.load_merchant_aliases() == {}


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

    monkeypatch.setattr(app, "create_server", lambda store, port, model, aliases: Server())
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


def test_an_import_ends_with_what_it_added_and_what_waits_in_the_panel(configured_dir, monkeypatch, capsys):
    Store(configured_dir / "close.sqlite3").import_message("old", [{
        "id": "old", "message_id": "old", "day": "2026-01-02", "merchant": "Antes", "account": "Tarjeta A",
        "amount_minor": 1000, "currency": "COP", "category": "Compras", "kind": "purchase", "decision": "personal",
        "reason": "Decidido.",
    }])

    def scan(store, *args, **kwargs):
        store.import_message("new", [{
            "id": "new", "message_id": "new", "day": "2026-01-03", "merchant": "Tienda", "account": "Tarjeta A",
            "amount_minor": 2000, "currency": "COP", "category": "Compras", "kind": "purchase", "decision": None,
            "reason": "Revisar.",
        }])
        store.record_extraction_failure("bad", "banco@example.test", "Aviso", "2026-01-04T10:00:00Z",
                                        "2026-01-04", "Dinero", "amount")

    monkeypatch.setattr(app, "scan", scan)
    monkeypatch.setattr(app, "run_complements", lambda *args: None)
    args = command(configured_dir, "scan", start="2026-01-01", end="2026-02-01")
    args.log_path = configured_dir / "logs" / "20261206-100000-scan.log"
    app.run(args)
    output = capsys.readouterr().out
    assert "Importacion terminada: 1 movimientos nuevos; 1 por decidir; 1 avisos sin extraer." in output
    assert f"Detalle en el registro: {args.log_path}" in output



@pytest.mark.parametrize("key", ["folder_scan_verifed", "graph_client_id"])
def test_an_unknown_monthly_close_key_stops_instead_of_being_ignored(configured_dir, key):
    update_close(**{key: True})
    for read in (runtime_config.runtime, runtime_config.close_settings):
        with pytest.raises(ValueError, match=f"monthly_close no admite {key}; las claves válidas son"):
            read()

def test_pilot_and_check_config_use_the_runtime(configured_dir, monkeypatch, capsys):
    piloted = []
    monkeypatch.setattr(app, "run_pilot", lambda store, data, settings, read_only: piloted.append(read_only))
    app.run(command(configured_dir, "pilot", read_only=True))
    assert piloted == [True]
    monkeypatch.setattr(app, "ollama_has_model", lambda url, model: True)
    (configured_dir / "graph_token_cache.bin").write_text("{}", encoding="utf-8")
    app.run(command(configured_dir, "check-config"))
    assert "Paso 0, remitentes y configuración presentes" in capsys.readouterr().out
    write_close_settings({**RUNTIME, "folder_scan_verified": False})
    with pytest.raises(SystemExit) as stopped:
        app.run(command(configured_dir, "check-config"))
    assert stopped.value.code == 1
    assert "folder_scan_verified" in capsys.readouterr().err


def test_an_owner_that_is_not_in_the_household_stops(configured_dir):
    with pytest.raises(ValueError, match="--owner debe ser"):
        app.run(command(configured_dir, "summary", owner="otra-persona"))


def test_check_config_warns_first_when_the_data_folder_is_synced(configured_dir, monkeypatch, capsys):
    monkeypatch.setattr(app, "synced_folder_warning", lambda folder: "Aviso: la carpeta de datos está en OneDrive.")
    monkeypatch.setattr(app, "ollama_has_model", lambda url, model: True)
    (configured_dir / "graph_token_cache.bin").write_text("{}", encoding="utf-8")
    app.run(command(configured_dir, "check-config"))
    captured = capsys.readouterr()
    assert captured.err.startswith("Aviso: la carpeta de datos está en OneDrive.")
    assert "Paso 0, remitentes y configuración presentes" in captured.out


def test_check_config_warns_when_other_accounts_reach_the_data(configured_dir, monkeypatch, capsys):
    checked = []
    monkeypatch.setattr(app, "shared_folder_warning", lambda folder: checked.append(folder) or f"Aviso: {folder.name}")
    monkeypatch.setattr(app, "ollama_has_model", lambda url, model: True)
    (configured_dir / "graph_token_cache.bin").write_text("{}", encoding="utf-8")
    app.run(command(configured_dir, "check-config"))
    assert configured_dir.resolve() in checked and app.data_root().resolve() in checked
    assert f"Aviso: {configured_dir.name}" in capsys.readouterr().err


def test_check_config_can_skip_ollama_for_the_launcher_that_starts_it(configured_dir, monkeypatch, capsys):
    def unreachable(url, model):
        return None

    monkeypatch.setattr(app, "ollama_has_model", unreachable)
    (configured_dir / "graph_token_cache.bin").write_text("{}", encoding="utf-8")
    with pytest.raises(SystemExit):
        app.run(command(configured_dir, "check-config"))
    assert "Ollama activo" in capsys.readouterr().err
    app.run(command(configured_dir, "check-config", skip_ollama=True))
    assert "Paso 0, remitentes y configuración presentes" in capsys.readouterr().out


def test_scan_reads_the_requested_range_and_then_the_complements(configured_dir, monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(app, "scan", lambda *args, **kwargs: calls.append((args[-2:], kwargs)))
    monkeypatch.setattr(app, "run_complements", lambda *args: calls.append("complements"))
    app.run(command(configured_dir, "scan", start="2026-01-01", end="2026-02-01"))
    assert calls[0] == ((date(2026, 1, 1), date(2026, 2, 1)),
                        {"read_only": False, "reprocess_empty": False, "incremental": False,
                         "relogin_minutes": app.RELOGIN_MINUTES, "capture_cases": False})
    assert calls[1] == "complements"
    assert "Importacion terminada: 0 movimientos nuevos; 0 por decidir; 0 avisos sin extraer." in capsys.readouterr().out
    calls.clear()
    app.run(command(configured_dir, "scan", read_only=True))
    assert calls[0][1]["read_only"] is True and "complements" not in calls
    with pytest.raises(ValueError, match="el rango debe contener dias"):
        app.run(command(configured_dir, "scan", start="2026-02-01", end="2026-02-01"))
    calls.clear()
    app.run(command(configured_dir, "scan"))
    assert calls[0][1]["incremental"] is True


@pytest.mark.parametrize("options,expected", [
    ({"read_only": True}, (date(2026, 1, 1), date(2027, 1, 1))),  # every month of the year that ended
    ({"end": "2026-12-01"}, (date(2026, 1, 1), date(2026, 12, 1))),
    ({}, (date(2027, 1, 1), date(2027, 1, 3))),  # incremental: what changed
])
def test_in_january_a_scan_without_a_start_still_has_days_to_read(configured_dir, monkeypatch, options, expected):
    class January(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2027, 1, 2, 12, tzinfo=tz)

    ranges = []
    monkeypatch.setattr(app, "datetime", January)
    monkeypatch.setattr(app, "scan", lambda *args, **kwargs: ranges.append(args[-2:]))
    monkeypatch.setattr(app, "run_complements", lambda *args: None)
    app.run(command(configured_dir, "scan", **options))
    assert ranges == [expected]


@pytest.mark.parametrize("arguments,error", [
    (["summary", "--reprocess-empty"], "--reprocess-empty"),
    (["scan", "--mailbox", "titular2"], "--mailbox"),
    (["summary", "--read-only"], "--read-only"),
    (["scan", "--lan"], "--lan"),
    (["scan", "--skip-ollama"], "--skip-ollama"),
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
    ({**RUNTIME, "folder_scan_verified": False}, True, date(2026, 1, 1), date(2026, 2, 1), "sin recorrido verificado.*folder_scan_verified"),
    (RUNTIME, False, date(2026, 1, 1), date(2026, 2, 1), "Aprueba primero los remitentes"),
    (RUNTIME, True, date(2026, 2, 1), date(2026, 2, 1), "anterior al fin"),
])
def test_scan_checks_its_settings_before_opening_a_mailbox(
    tmp_path, preferences, monkeypatch, settings, approved, start, end, error,
):
    from dataclasses import replace

    store = Store(tmp_path / "close.sqlite3")
    store.configure(preferences.to_dict())
    monkeypatch.setattr(app, "open_source", lambda *a, **k: pytest.fail("Mailbox opened"))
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
    for error in ("Se requiere Ollama activo", "no está instalado"):
        with pytest.raises(app.LocalModelError, match=error):
            app.require_model(SCAN_SETTINGS)


def _capture_scan(tmp_path, preferences, monkeypatch, bodies, models):
    """A scan over notices by id, where each id's model answer comes from `models` (None: no model call)."""
    store = Store(tmp_path / "capture.sqlite3")
    store.configure(preferences.to_dict())
    current = []

    class Reader:
        active_folder = ("dinero",)
        client = SimpleNamespace(on_wait=None)

        def checkpoint_key(self, candidate):
            return candidate.item_id

        def read(self, candidate):
            return Mail(candidate.item_id, preferences.approved_senders[0], "Aviso",
                        "2026-10-14T16:47:00Z", bodies[candidate.item_id])

        def walk_folders(self, limit, visit):
            for identity in bodies:
                visit(Candidate(identity, preferences.approved_senders[0], "Aviso"))
            return []

    class Router:
        def complete_json(self, system, user):
            return models[current[-1]].complete_json(system, user)

        def suggest_categories(self, merchants, categories, examples=None):
            return models[current[-1]].suggest_categories(merchants, categories, examples)

    def extraction(mail, prefs, model, *args, **kwargs):
        current.append(mail.id)
        return extract(mail, prefs, model, *args, **kwargs)

    monkeypatch.setattr(app, "open_source", lambda *args: nullcontext(Reader()))
    monkeypatch.setattr(app, "extract", extraction)
    monkeypatch.setattr(app, "OllamaJsonModel", lambda *args: Router())
    monkeypatch.setattr(app, "require_model", lambda settings: None)
    monkeypatch.setattr(app.credit_ledger, "load_configs", lambda: [])
    settings = {"folder_scan_verified": True,
                "ollama_url": "http://127.0.0.1:11434", "ollama_model": "test", "max_messages": 10}
    return store, (store, tmp_path, settings, preferences, date(2026, 10, 1), date(2026, 11, 1))


def _three_notices():
    bodies = {"fixed": CARD_NOTICE, "good": "Tienda $ 1.234,56", "bad": "Tienda $ 1.234,56"}
    models = {"good": FakeExtractionModel(), "bad": FakeExtractionModel(merchant="Inventado")}
    return bodies, models


def _captured(tmp_path):
    from monthly_close.model_cases import real_dir

    return sorted(real_dir(tmp_path).glob("*.json")) if real_dir(tmp_path).exists() else []


def test_scan_saves_cases_only_when_asked_and_only_for_the_model(tmp_path, preferences, monkeypatch):
    from monthly_close.model_cases import load_cases, real_dir

    bodies, models = _three_notices()
    (tmp_path / "off").mkdir()
    _, off_args = _capture_scan(tmp_path / "off", preferences, monkeypatch, bodies, models)
    app.scan(*off_args)
    assert not real_dir(tmp_path / "off").exists()
    store, args = _capture_scan(tmp_path, preferences, monkeypatch, bodies, models)
    app.scan(*args, capture_cases=True)
    cases = {case.id: case for case in load_cases(real_dir(tmp_path))}
    assert len(_captured(tmp_path)) == 2 and set(cases) == {"good", "bad"}
    assert not any(case.confirmed or case.note for case in cases.values())
    assert cases["bad"].expected.outcome == "queued" and cases["bad"].expected.field == "merchant"
    good = cases["good"]
    assert good.origin == "real" and good.expected.outcome == "events"
    assert {"id", "merchant", "amount_minor", "currency", "day", "kind", "category", "account"} == set(good.expected.events[0])
    assert good.context.preferences == preferences.to_dict()


def test_a_captured_case_is_not_rewritten_on_a_later_scan(tmp_path, preferences, monkeypatch):
    bodies, models = _three_notices()
    store, args = _capture_scan(tmp_path, preferences, monkeypatch, bodies, models)
    app.scan(*args, capture_cases=True)
    before = {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in _captured(tmp_path)}
    app.scan(*args, capture_cases=True)
    assert before == {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in _captured(tmp_path)}


def test_a_notice_that_fails_validation_is_captured_and_queued(tmp_path, preferences, monkeypatch):
    store, args = _capture_scan(
        tmp_path, preferences, monkeypatch, {"boom": "Tienda $ 1.234,56"},
        {"boom": FakeExtractionModel(account="Cuenta inexistente")},
    )
    app.scan(*args, capture_cases=True)
    assert [row["field"] for row in store.state()["extraction_failures"]] == ["invalid"]
    assert store.state()["transactions"] == []
    [path] = _captured(tmp_path)
    assert json.loads(path.read_text(encoding="utf-8"))["expected"]["outcome"] == "error"
    assert not store.seen("boom")


def test_an_ollama_failure_during_capture_writes_no_case(tmp_path, preferences, monkeypatch):
    class Failing:
        def complete_json(self, system, user):
            raise app.LocalModelError("Ollama no responde")

    store, args = _capture_scan(tmp_path, preferences, monkeypatch, {"down": "Tienda $ 1.234,56"}, {"down": Failing()})
    with pytest.raises(app.LocalModelError):
        app.scan(*args, capture_cases=True)
    assert _captured(tmp_path) == [] and not store.seen("down")


@pytest.mark.parametrize("argv", [
    ["pilot", "--save-cases"], ["scan", "--read-only", "--save-cases"], ["summary", "--save-cases"],
])
def test_save_cases_is_refused_outside_scan(argv, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["monthly_close", *argv])
    with pytest.raises(SystemExit) as stop:
        app.main()
    assert stop.value.code == 2


def _notice_scan(tmp_path, preferences, monkeypatch, model, notices=("one",)):
    """A scan over card notices for "Tienda" whose model answers extraction and categories."""
    store = Store(tmp_path / "notices.sqlite3")
    store.configure(preferences.to_dict())

    class Reader:
        active_folder = ("dinero",)
        client = SimpleNamespace(on_wait=None)

        def checkpoint_key(self, candidate):
            return candidate.item_id

        def read(self, candidate):
            return Mail(candidate.item_id, preferences.approved_senders[0], "Aviso",
                        "2026-02-15T12:00:00Z", "Tienda $ 1.234,56")

        def walk_folders(self, limit, visit):
            for identity in notices:
                visit(Candidate(identity, preferences.approved_senders[0], "Aviso"))
            return []

    monkeypatch.setattr(app, "open_source", lambda *args: nullcontext(Reader()))
    monkeypatch.setattr(app, "OllamaJsonModel", lambda *args: model)
    monkeypatch.setattr(app, "require_model", lambda settings: None)
    monkeypatch.setattr(app.credit_ledger, "load_configs", lambda: [])
    settings = {"folder_scan_verified": True,
                "ollama_url": "http://127.0.0.1:11434", "ollama_model": "test", "max_messages": 10}
    return store, (store, tmp_path, settings, preferences, date(2026, 2, 1), date(2026, 3, 1))


class CategorizingModel(FakeExtractionModel):
    def __init__(self, answer=None, **updates):
        super().__init__(**updates)
        self.asked = []
        self.answer = answer

    def suggest_categories(self, merchants, categories, examples=None):
        self.asked.append(merchants)
        if isinstance(self.answer, Exception):
            raise self.answer
        return {"suggestions": [{"merchant": m, "category": self.answer} for m in merchants]}


def test_a_notice_purchase_takes_the_category_of_the_persons_rule(tmp_path, preferences, monkeypatch):
    model = CategorizingModel("Vacaciones")
    store, args = _notice_scan(tmp_path, preferences, monkeypatch, model)
    store.add_rule("Tienda", "Transporte", "personal")
    app.scan(*args)
    [row] = store.state()["transactions"]
    assert row["category"] == "Transporte" and row["decision"] == "personal"
    assert model.asked == []


def test_a_notice_purchase_without_rule_or_history_asks_the_model_for_its_category(
    tmp_path, preferences, monkeypatch,
):
    model = CategorizingModel("Vacaciones")
    store, args = _notice_scan(tmp_path, preferences, monkeypatch, model)
    app.scan(*args)
    state = store.state()
    [row] = state["transactions"]
    assert row["category"] == "Vacaciones" and "Ollama" in row["reason"] and row["decision"] is None
    assert state["category_suggestions"] == {row["id"]: {"category": "Vacaciones", "source": "ollama"}}


def test_an_ollama_failure_while_categorizing_notices_does_not_stop_the_import(
    tmp_path, preferences, monkeypatch, capsys,
):
    model = CategorizingModel(app.LocalModelError("Ollama no responde"))
    store, args = _notice_scan(tmp_path, preferences, monkeypatch, model, notices=("one", "two"))
    app.scan(*args)
    rows = store.state()["transactions"]
    assert len(rows) == 2 and {row["category"] for row in rows} == {"Compras"}
    assert capsys.readouterr().out.count("Ollama no respondio") == 1
    assert len(model.asked) == 1


class MalformedReader:
    """Three notices; the middle one cannot be read until it is repaired."""

    active_folder = ("dinero",)
    client = SimpleNamespace(on_wait=None)
    broken = True
    dated = True

    def __init__(self, sender):
        self.sender = sender
        self._received = {name: "2026-02-15T12:00:00Z" for name in ("one", "bad", "two")} if self.dated else {}

    def checkpoint_key(self, candidate):
        return candidate.item_id

    def read(self, candidate):
        if candidate.item_id == "bad" and self.broken:
            raise MalformedNotice("Encabezado Message-ID ausente, defectuoso o ambiguo.")
        return Mail(candidate.item_id, self.sender, "Aviso", "2026-02-15T12:00:00Z", "Tienda $ 1.234,56")

    def walk_folders(self, limit, visit):
        for name in ("one", "bad", "two"):
            visit(Candidate(name, self.sender, f"Aviso {name}"))
        return []


def _malformed_scan(tmp_path, preferences, monkeypatch, reader):
    store, args = _notice_scan(tmp_path, preferences, monkeypatch, FakeExtractionModel())
    monkeypatch.setattr(app, "open_source", lambda *a: nullcontext(reader))
    return store, args


def test_an_unreadable_notice_is_queued_and_leaves_the_queue_once_it_can_be_read(
    tmp_path, preferences, monkeypatch,
):
    reader = MalformedReader(preferences.approved_senders[0])
    store, args = _malformed_scan(tmp_path, preferences, monkeypatch, reader)
    app.scan(*args)
    [failure] = store.state()["extraction_failures"]
    assert (failure["field"], failure["subject"], failure["day"]) == ("unreadable", "Aviso bad", "2026-02-15")
    assert store.seen("one") and store.seen("two") and not store.seen("bad")
    app.scan(*args)
    assert len(store.state()["extraction_failures"]) == 1  # retried, never repeated
    reader.broken = False
    app.scan(*args)
    assert store.state()["extraction_failures"] == [] and store.seen("bad")


def test_a_dismissed_unreadable_notice_is_not_queued_again(tmp_path, preferences, monkeypatch):
    store, args = _malformed_scan(
        tmp_path, preferences, monkeypatch, MalformedReader(preferences.approved_senders[0]),
    )
    app.scan(*args)
    store.dismiss_failure(store.state()["extraction_failures"][0]["message_id"])
    app.scan(*args)
    assert store.state()["extraction_failures"] == []


def test_an_unreadable_notice_without_a_list_date_still_stops(tmp_path, preferences, monkeypatch):
    monkeypatch.setattr(MalformedReader, "dated", False)
    store, args = _malformed_scan(
        tmp_path, preferences, monkeypatch, MalformedReader(preferences.approved_senders[0]),
    )
    with pytest.raises(MalformedNotice):
        app.scan(*args)


def test_a_failure_after_the_extraction_is_not_blamed_on_the_notice(tmp_path, preferences, monkeypatch):
    store, args = _notice_scan(tmp_path, preferences, monkeypatch, FakeExtractionModel())

    def broken(*a):
        raise ValueError("Fallo posterior.")

    monkeypatch.setattr(app, "propose_purchase_categories", broken)
    with pytest.raises(ValueError, match="Fallo posterior"):
        app.scan(*args)
    assert store.state()["extraction_failures"] == []
