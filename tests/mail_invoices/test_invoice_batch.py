import sqlite3
from contextlib import nullcontext
from dataclasses import asdict, replace
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from zipfile import ZipFile

import pytest
from openpyxl import Workbook, load_workbook

from mail_invoices import batch_workflow
from mail_invoices.batch_state import BatchMessage, BatchStateStore, batch_lock, batch_scope
from mail_invoices.batch_review import prepare_pdf_preview
from mail_invoices.classification_decisions import ClassificationDecisionStore
from mail_invoices.documents import InvoiceCandidate
from mail_invoices.folders import IncomingMessage
from mail_invoices.mailbox import MailboxError, MessageChanged
from mail_invoices.review import ReviewItem
from mail_invoices.settings import MailSettings
from mail_invoices.workbook import InvoiceWorkbook, ReviewedInvoice


@pytest.fixture(autouse=True)
def unchanged_message(monkeypatch):
    """These tests have no mailbox: the approved message is the reviewed one unless a test says otherwise."""
    monkeypatch.setattr(batch_workflow, "verify_unchanged", lambda mailbox, message: None, raising=False)


def pending(number="TEST-1"):
    candidate = InvoiceCandidate(
        "synthetic.xml", "digest", number, "Synthetic SAS", date(2026, 10, 31),
        Decimal("100"), "COP", method="xml", descriptions=("Consulta general",),
    )
    return BatchMessage(
        number, "sender@example.invalid", f"Factura {number}",
        [ReviewItem(candidate, f"Factura {number}")],
        IncomingMessage(
            "sender@example.invalid", f"Factura {number}", "Synthetic SAS", "Consulta",
            ({"supplier": "Synthetic SAS", "descriptions": "Consulta general", "evidence": ""},),
        ), folder="Salud",
    )


def approved(number="TEST-1"):
    return replace(
        pending(number), state="approved", approver="Santi", approved_at="2026-10-31T00:00:00+00:00",
        invoices=[ReviewedInvoice(
            "Synthetic", "Synthetic SAS", date(2026, 10, 31), Decimal("100"), number, "COP",
        )],
    )


@pytest.fixture
def stores(tmp_path):
    path = tmp_path / "book.xlsx"
    book = Workbook()
    sheet = book.active
    sheet.title = "Hoja1"
    for column, header in enumerate(("Empresa", "Razón Social", "Fecha", "Valor"), 2):
        sheet.cell(2, column, header)
    book.save(path)
    book.close()
    return (
        BatchStateStore(tmp_path / "state.sqlite3", "test"),
        InvoiceWorkbook(path, tmp_path / "backups"),
        ClassificationDecisionStore(tmp_path / "decisions.sqlite3"),
    )


def test_state_survives_reopening_and_is_scoped(stores):
    journal, _, _ = stores
    journal.save([pending(), approved("TEST-2")])
    loaded = BatchStateStore(journal.path, "test").load()
    assert loaded == [pending(), approved("TEST-2")]
    assert BatchStateStore(journal.path, "other-mailbox").load() == []
    updated = replace(loaded[1], state="registered")
    journal.save([updated])
    assert {message.conversation: message.state for message in journal.load()} == {
        "TEST-1": "pending", "TEST-2": "registered",
    }


def test_invalid_approval_batch_is_atomic(stores):
    journal, _, _ = stores
    with pytest.raises(ValueError):
        journal.save([approved(), replace(approved("TEST-2"), approver="")])
    assert journal.load() == []
    with pytest.raises(ValueError):
        journal.save([replace(approved(), errors=["unreadable attachment"])])


def test_scope_changes_when_workbook_or_profile_changes(tmp_path):
    settings = MailSettings("11111111-2222-3333-4444-555555555555", tmp_path / "book", tmp_path, "Hoja1", 3)
    assert batch_scope(settings) != batch_scope(replace(settings, workbook=tmp_path / "other"))
    assert batch_scope(settings) != batch_scope(replace(settings, graph_client_id="99999999-2222-3333-4444-555555555555"))


def test_lock_prevents_concurrent_execution_and_releases_after_exception(tmp_path):
    path = tmp_path / "batch.lock"
    with pytest.raises(RuntimeError):
        with batch_lock(path):
            with pytest.raises(ValueError, match="ejecucion"):
                with batch_lock(path):
                    pytest.fail("Concurrent batch acquired lock")
            raise RuntimeError("Synthetic failure")
    with batch_lock(path):
        pass


def mock_folders(monkeypatch):
    monkeypatch.setattr(batch_workflow, "discover_folders", lambda page: [SimpleNamespace(path="Salud")])


def test_approved_execution_records_and_persists_before_move(stores, monkeypatch):
    journal, workbook, decisions = stores
    message = replace(approved(), approved_device="Celular")
    journal.save([message])
    mock_folders(monkeypatch)
    states = []

    def move(page, data, folder, *, approved, before_move):
        assert approved and data["eligible"]
        assert journal.load()[0].state == "registered"
        assert workbook.registration_status(
            "TEST-1", "Synthetic SAS", date(2026, 10, 31), Decimal("100"), "COP",
        ) == "registered"
        before_move()
        states.append(journal.load()[0].state)

    monkeypatch.setattr(batch_workflow, "move_registered_message", move)
    batch_workflow.execute_message(message, journal, workbook, decisions, None)
    assert states == ["moving"]
    assert journal.load()[0].state == "moved"
    assert decisions.load()[0].folder == "Salud"
    # The confirmed example keeps who approved it and from which paired device.
    with sqlite3.connect(decisions.path) as connection:
        assert connection.execute("SELECT approver, device FROM decisions").fetchall() == [("Santi", "Celular")]


def test_registered_resume_does_not_write_excel_again(stores, monkeypatch):
    journal, workbook, decisions = stores
    message = approved()
    workbook.record(message.invoices)
    message.state = "registered"
    journal.save([message])
    before = workbook.path.read_bytes()
    mock_folders(monkeypatch)
    monkeypatch.setattr(workbook, "record", lambda invoices: pytest.fail("Excel rewritten"))
    monkeypatch.setattr(
        batch_workflow, "move_registered_message",
        lambda page, data, folder, *, approved, before_move: before_move(),
    )
    batch_workflow.execute_message(journal.load()[0], journal, workbook, decisions, None)
    assert journal.load()[0].state == "moved"
    assert workbook.path.read_bytes() == before


def test_crash_after_excel_before_state_save_does_not_duplicate(stores, monkeypatch):
    journal, workbook, decisions = stores
    message = approved()
    journal.save([message])
    # Represents a crash after record() committed but before registered was persisted.
    workbook.record(message.invoices)
    mock_folders(monkeypatch)
    monkeypatch.setattr(
        batch_workflow, "move_registered_message",
        lambda page, data, folder, *, approved, before_move: before_move(),
    )
    batch_workflow.execute_message(journal.load()[0], journal, workbook, decisions, None)
    book = load_workbook(workbook.path)
    try:
        assert book["Hoja1"].max_row == 3
    finally:
        book.close()
    assert journal.load()[0].state == "moved"


@pytest.mark.parametrize("verified", [True, False])
def test_uncertain_movement_resume_only_verifies_never_repeats(stores, monkeypatch, verified):
    journal, workbook, decisions = stores
    message = replace(approved(), state="moving")
    workbook.record(message.invoices)
    journal.save([message])
    mock_folders(monkeypatch)
    monkeypatch.setattr(batch_workflow, "move_registered_message", lambda *a, **kw: pytest.fail("Move repeated"))

    def verify(page, data, folder):
        if not verified:
            raise LookupError("Destination not verified")

    monkeypatch.setattr(batch_workflow, "verify_destination", verify)
    if verified:
        batch_workflow.execute_message(journal.load()[0], journal, workbook, decisions, None)
        assert journal.load()[0].state == "moved"
    else:
        with pytest.raises(LookupError):
            batch_workflow.execute_message(journal.load()[0], journal, workbook, decisions, None)
        assert journal.load()[0].state == "moving"
        assert journal.load()[0].last_error == "Destination not verified"


def test_failed_move_after_click_is_durable_and_not_retried(stores, monkeypatch):
    journal, workbook, decisions = stores
    message = approved()
    journal.save([message])
    mock_folders(monkeypatch)

    def move(page, data, folder, *, approved, before_move):
        before_move()
        raise LookupError("Uncertain result")

    monkeypatch.setattr(batch_workflow, "move_registered_message", move)
    with pytest.raises(LookupError):
        batch_workflow.execute_message(message, journal, workbook, decisions, None)
    assert journal.load()[0].state == "moving"


def test_registration_conflict_blocks_move(stores, monkeypatch):
    journal, workbook, decisions = stores
    message = replace(approved(), state="registered")
    journal.save([message])
    monkeypatch.setattr(batch_workflow, "move_registered_message", lambda *a, **kw: pytest.fail("Move attempted"))
    with pytest.raises(ValueError, match="registro"):
        batch_workflow.execute_message(message, journal, workbook, decisions, None)
    assert journal.load()[0].state == "blocked"
    assert not decisions.path.exists()


@pytest.mark.parametrize("state", ["approved", "registered"])
def test_company_conflict_is_durable_and_can_be_reapproved(stores, monkeypatch, state):
    from mail_invoices.workbook import WorkbookError

    journal, workbook, decisions = stores
    message = approved()
    workbook.record(message.invoices)
    message.invoices = [replace(message.invoices[0], company="Wrong company")]
    message.state = state
    journal.save([message])
    before = workbook.path.read_bytes()
    mock_folders(monkeypatch)
    monkeypatch.setattr(batch_workflow, "move_registered_message", lambda *a, **kw: pytest.fail("Unexpected move"))
    with pytest.raises((WorkbookError, ValueError)):
        batch_workflow.execute_message(message, journal, workbook, decisions, None)
    assert journal.load()[0].state == "blocked"
    assert workbook.path.read_bytes() == before
    corrected = replace(journal.load()[0], state="approved",
                        invoices=approved().invoices, approver="New approver")
    journal.save([corrected])
    monkeypatch.setattr(
        batch_workflow, "move_registered_message",
        lambda page, data, folder, *, approved, before_move: before_move(),
    )
    batch_workflow.execute_message(journal.load()[0], journal, workbook, decisions, None)
    assert journal.load()[0].state == "moved"


def test_open_workbook_keeps_approval_for_retry(stores, monkeypatch):
    journal, workbook, decisions = stores
    message = approved()
    journal.save([message])
    lock = workbook.path.with_name("~$" + workbook.path.name)
    lock.write_bytes(b"")
    monkeypatch.setattr(batch_workflow, "move_registered_message", lambda *a, **kw: pytest.fail("Move attempted"))
    with pytest.raises(PermissionError):
        batch_workflow.execute_message(message, journal, workbook, decisions, None)
    assert journal.load()[0].state == "approved"
    lock.unlink()
    mock_folders(monkeypatch)
    monkeypatch.setattr(
        batch_workflow, "move_registered_message",
        lambda page, data, folder, *, approved, before_move: before_move(),
    )
    batch_workflow.execute_message(journal.load()[0], journal, workbook, decisions, None)
    assert journal.load()[0].state == "moved"


@pytest.mark.parametrize("state", ["pending", "blocked", "moved"])
def test_non_executable_states_have_no_side_effects(stores, state):
    journal, _, _ = stores
    message = replace(approved(), state=state)
    batch_workflow.execute_message(message, journal, None, None, None)
    assert not journal.path.exists()


def test_preparation_does_not_store_raw_evidence_or_paths():
    message = pending()
    candidate = replace(message.items[0].candidate, source=r"C:\private\invoice.xml", evidence="Sensitive raw text")
    raw = {
        "conversation": "TEST", "sender": message.sender, "subject": message.subject,
        "errors": [], "review_items": [ReviewItem(candidate, message.subject)],
        "classification_context": asdict(message.context),
    }
    prepared = BatchMessage.from_report(raw)
    assert prepared.items[0].candidate.evidence == ""
    assert prepared.items[0].candidate.source == "invoice.xml"


def test_preparation_preserves_only_relative_archive_source():
    message = pending()
    candidate = replace(
        message.items[0].candidate,
        source="classification-1/invoice.zip:Facturas/invoice.xml",
    )
    raw = {
        "conversation": "TEST", "sender": message.sender, "subject": message.subject,
        "errors": [], "review_items": [replace(message.items[0], candidate=candidate)],
        "classification_context": asdict(message.context),
    }

    prepared = BatchMessage.from_report(raw)

    assert prepared.items[0].candidate.source == "classification-1/invoice.zip:Facturas/invoice.xml"


def test_pdf_preview_accepts_only_files_inside_the_run_directory(tmp_path):
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    direct_pdf = run_dir / "invoice.pdf"
    direct_pdf.write_bytes(b"%PDF synthetic")
    outside_pdf = tmp_path / "outside.pdf"
    outside_pdf.write_bytes(b"%PDF outside")

    assert prepare_pdf_preview(run_dir, "invoice.pdf") == direct_pdf
    assert prepare_pdf_preview(run_dir, "../outside.pdf") is None
    assert prepare_pdf_preview(None, "invoice.pdf") is None


def test_pdf_preview_extracts_only_an_unambiguous_zip_document(tmp_path):
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    archive_path = run_dir / "invoice.zip"
    with ZipFile(archive_path, "w") as archive:
        archive.writestr("Facturas/invoice.xml", b"<invoice />")
        archive.writestr("Facturas/invoice.pdf", b"%PDF matching")
        archive.writestr("other.pdf", b"%PDF unrelated")

    preview = prepare_pdf_preview(run_dir, "invoice.zip:Facturas/invoice.xml")
    assert preview is not None
    assert preview.read_bytes() == b"%PDF matching"

    ambiguous_path = run_dir / "ambiguous.zip"
    with ZipFile(ambiguous_path, "w") as archive:
        archive.writestr("invoice.xml", b"<invoice />")
        archive.writestr("one.pdf", b"%PDF one")
        archive.writestr("two.pdf", b"%PDF two")
    assert prepare_pdf_preview(run_dir, "ambiguous.zip:invoice.xml") is None


def test_model_rejection_is_correctable_without_bypassing_other_errors(tmp_path):
    message = pending()
    item = replace(message.items[0], rejected_model_fields=("number",))
    raw = {
        "conversation": "TEST", "sender": message.sender, "subject": message.subject,
        "errors": [
            "Campos de Ollama rechazados: number",
            "El número del asunto no coincide con el del documento: TEST-1",
        ], "review_items": [item],
        "classification_context": asdict(message.context),
    }

    prepared = BatchMessage.from_report(raw)
    assert prepared.errors == []
    assert prepared.warnings == [
        "El número del asunto no coincide con el del documento: TEST-1",
    ]
    assert prepared.items[0].rejected_model_fields == ("number",)
    journal = BatchStateStore(tmp_path / "state.sqlite3", "test")
    journal.save([prepared])
    assert journal.load()[0].warnings == prepared.warnings

    raw["errors"].append("Unreadable attachment")
    assert BatchMessage.from_report(raw).errors == ["Unreadable attachment"]


def test_changed_registered_message_requires_manual_reapproval(stores, monkeypatch):
    journal, workbook, decisions = stores
    message = approved()
    workbook.record(message.invoices)
    message.state = "registered"
    journal.save([message])
    mock_folders(monkeypatch)
    monkeypatch.setattr(
        batch_workflow, "move_registered_message",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            MessageChanged("El cuerpo del correo cambió después de revisarlo; movimiento bloqueado")
        ),
    )

    with pytest.raises(LookupError, match="cuerpo del correo cambió"):
        batch_workflow.execute_message(message, journal, workbook, decisions, None)

    persisted = journal.load()[0]
    assert persisted.state == "blocked"
    assert persisted.last_error == "El cuerpo del correo cambió después de revisarlo; movimiento bloqueado"


@pytest.mark.parametrize("error,state", [
    (MessageChanged("El cuerpo del correo cambió después de revisarlo; movimiento bloqueado"), "blocked"),
    # An unreachable mailbox says nothing about the message: the approval is kept.
    (MailboxError("Graph respondio 503"), "approved"),
])
def test_excel_is_not_written_when_the_approved_message_cannot_be_confirmed(stores, monkeypatch, error, state):
    journal, workbook, decisions = stores
    message = approved()
    journal.save([message])
    before = workbook.path.read_bytes()

    def fail(mailbox, data):
        assert (data["conversation"], data["body_digest"]) == (message.conversation, message.body_digest)
        raise error

    monkeypatch.setattr(batch_workflow, "verify_unchanged", fail, raising=False)
    monkeypatch.setattr(batch_workflow, "move_registered_message", lambda *a, **kw: pytest.fail("Move attempted"))
    with pytest.raises(type(error)):
        batch_workflow.execute_message(message, journal, workbook, decisions, None)
    assert workbook.path.read_bytes() == before
    assert journal.load()[0].state == state
    assert journal.load()[0].last_error == str(error)
    assert not decisions.path.exists()


def blocked_message():
    return replace(approved(), state="blocked", body_digest="old", last_error="Message body changed after review")


def test_a_changed_blocked_message_is_reviewed_again_from_its_current_content():
    blocked = replace(blocked_message(), approved_device="Celular")
    current = replace(pending(), body_digest="new", folder="Hogar")
    renewed = batch_workflow.renewed_message(blocked, current)
    # What is shown for review comes from the current message, never from the old approval.
    assert renewed.state == "blocked" and renewed.body_digest == "new" and renewed.invoices == []
    assert renewed.items == current.items and renewed.folder == "Hogar"
    assert (renewed.approver, renewed.approved_device, renewed.approved_at) == (
        blocked.approver, "Celular", blocked.approved_at,
    )
    assert "cambió" in renewed.last_error
    retitled = replace(pending(), subject="Otro asunto", body_digest="old")
    assert batch_workflow.renewed_message(blocked, retitled).subject == "Otro asunto"


@pytest.mark.parametrize("current", [
    replace(pending(), body_digest="old"),  # an Excel conflict keeps the person's corrections
    replace(pending(), body_digest=""),
    replace(pending(), body_digest="new", errors=["Unreadable attachment"]),
])
def test_a_blocked_message_is_kept_without_a_readable_change(current):
    assert batch_workflow.renewed_message(blocked_message(), current) is None


@pytest.mark.parametrize("state", ["approved", "registered", "moving", "moved"])
def test_reading_the_mailbox_never_replaces_approved_work(state):
    existing = replace(blocked_message(), state=state)
    assert batch_workflow.renewed_message(existing, replace(pending(), body_digest="new")) is None


def test_new_and_pending_messages_take_what_was_just_read():
    current = replace(pending(), body_digest="new")
    assert batch_workflow.renewed_message(None, current) is current
    assert batch_workflow.renewed_message(pending(), current) is current


@pytest.mark.parametrize("registered", [False, True])
def test_a_changed_blocked_message_can_be_approved_again_and_moved(stores, monkeypatch, tmp_path, registered):
    from mail_invoices.batch_review import approve_batch

    journal, workbook, decisions = stores
    settings = MailSettings("11111111-2222-3333-4444-555555555555", workbook.path, tmp_path / "backups", "Hoja1", 20)
    journal = BatchStateStore(journal.path, batch_scope(settings))
    journal.save([blocked_message()])
    if registered:
        workbook.record(approved().invoices)
    monkeypatch.setattr(batch_workflow, "batch_state_path", lambda: journal.path)
    monkeypatch.setattr(batch_workflow, "decisions_path", lambda: decisions.path)
    monkeypatch.setattr(batch_workflow, "open_mailbox", lambda config: nullcontext(None))
    mock_folders(monkeypatch)
    current = pending()
    monkeypatch.setattr(batch_workflow, "simulate_classification", lambda *args, **kwargs: {"messages": [{
        "conversation": current.conversation, "sender": current.sender, "subject": current.subject,
        "errors": [], "review_items": current.items, "classification_context": asdict(current.context),
        "folder": "Salud", "body_digest": "new",
    }]})

    class Review:
        def __init__(self, messages, folders, config, journal, attachment_dir, lan=None):
            self.messages, self.journal = messages, journal

        def run(self):
            assert [message.state for message in self.messages] == ["blocked"]  # never approved by itself
            invoice = approved().invoices[0]
            approve_batch(self.messages, ["Salud"], self.journal, workbook, {
                "approver": "Santi", "messages": [{
                    "id": current.conversation, "folder": "Salud", "invoices": [{
                        "company": invoice.company, "legal_name": invoice.legal_name,
                        "issued": invoice.issued.isoformat(), "amount": str(invoice.amount),
                        "number": invoice.number, "currency": invoice.currency,
                    }],
                }],
            })
            return True

        def executing(self):
            pass

        def finish(self, result):
            pass

    monkeypatch.setattr(batch_workflow, "BatchReviewPanel", Review)
    checked = []

    def verify(mailbox, data):
        checked.append(data["body_digest"])
        if data["body_digest"] != "new":
            raise MessageChanged("El cuerpo del correo cambió después de revisarlo; movimiento bloqueado")

    monkeypatch.setattr(batch_workflow, "verify_unchanged", verify)
    monkeypatch.setattr(
        batch_workflow, "move_registered_message",
        lambda page, data, folder, *, approved, before_move: before_move(),
    )
    assert batch_workflow.process_invoice_batch(settings, 30, False, 5) == 0
    assert checked == ["new"]
    assert journal.load()[0].state == "moved"
    book = load_workbook(workbook.path)
    numbers = [row[0] for row in book["Hoja1"].iter_rows(min_row=2, min_col=6, max_col=6, values_only=True)]
    book.close()
    assert numbers.count("TEST-1") == 1


def test_blocked_records_do_not_starve_ready_pending_messages():
    blocked = replace(pending("BLOCKED"), state="blocked")
    error = replace(pending("ERROR"), errors=["Unreadable attachment"])
    ready = pending("READY")
    done = replace(approved("DONE"), state="moved")
    assert batch_workflow._active_messages([blocked, error, done, ready], 1) == [ready]


@pytest.mark.parametrize("resume", [True, False])
def test_batch_orchestrator_limits_execution_and_resumes_without_scan(
    stores, monkeypatch, tmp_path, resume,
):
    journal, workbook, _ = stores
    settings = MailSettings("11111111-2222-3333-4444-555555555555", workbook.path, tmp_path / "backups", "Hoja1", 20)
    journal = BatchStateStore(journal.path, batch_scope(settings))
    journal.save([approved(f"TEST-{index}") for index in range(1, 5)])
    monkeypatch.setattr(batch_workflow, "batch_state_path", lambda: journal.path)
    monkeypatch.setattr(batch_workflow, "decisions_path", lambda: tmp_path / "decisions.sqlite3")
    scanned = []
    mailbox = SimpleNamespace()

    def simulate(config, days, history, use_model, *, include_review_items, attachment_dir, mailbox):
        assert config.batch_limit == 2 and include_review_items
        assert attachment_dir.is_dir()
        assert mailbox is shared_mailbox
        scanned.append(True)
        return {"folders": ["Salud"], "messages": []}

    shared_mailbox = mailbox
    monkeypatch.setattr(batch_workflow, "simulate_classification", simulate)
    mock_folders(monkeypatch)
    closed, launched = [], []

    class Session:
        def __enter__(self):
            launched.append(True)
            return mailbox

        def __exit__(self, *args):
            closed.append(True)
            return False

    monkeypatch.setattr(batch_workflow, "open_mailbox", lambda config: Session())

    review_dirs = []

    class Review:
        def __init__(self, messages, folders, config, journal, attachment_dir, lan=None):
            assert len(messages) == 2
            assert attachment_dir.is_dir()
            review_dirs.append(attachment_dir)

        def run(self):
            return True

        def executing(self):
            phases.append("executing")

        def finish(self, result):
            phases.append(("finish", result["summary"]))

    phases = []
    monkeypatch.setattr(batch_workflow, "BatchReviewPanel", Review)
    executed = []

    def execute(message, journal, store, decisions, session):
        assert session is mailbox
        executed.append(message.conversation)
        message.state = "moved"
        journal.save([message])

    monkeypatch.setattr(batch_workflow, "execute_message", execute)
    assert batch_workflow.process_invoice_batch(settings, 30, False, 2, resume=resume) == 0
    assert executed == ["TEST-1", "TEST-2"]
    assert len(scanned) == (0 if resume else 1)
    assert closed == [True] and launched == [True]
    assert not review_dirs[0].exists()
    assert len([m for m in journal.load() if m.state == "approved"]) == 2
    # The panel shows progress and then the outcome of the executed messages.
    assert phases == ["executing", ("finish", "2 archivados y verificados")]


@pytest.mark.parametrize("cancel", [True, False])
def test_batch_cancellation_or_failure_stops_other_durable_approvals(
    stores, monkeypatch, tmp_path, cancel,
):
    journal, workbook, _ = stores
    settings = MailSettings("11111111-2222-3333-4444-555555555555", workbook.path, tmp_path, "Hoja1", 3)
    journal = BatchStateStore(journal.path, batch_scope(settings))
    journal.save([approved("TEST-1"), approved("TEST-2")])
    original = workbook.path.read_bytes()
    monkeypatch.setattr(batch_workflow, "batch_state_path", lambda: journal.path)
    monkeypatch.setattr(batch_workflow, "decisions_path", lambda: tmp_path / "decisions.sqlite3")
    mock_folders(monkeypatch)
    closed, attempted = [], []

    class Session:
        def __enter__(self):
            return SimpleNamespace()

        def __exit__(self, *args):
            closed.append(True)
            return False

    class Review:
        def __init__(self, *args, **kwargs):
            pass

        def run(self):
            return not cancel

        def executing(self):
            pass

        def finish(self, result):
            finished.append(result)

    finished = []
    monkeypatch.setattr(batch_workflow, "open_mailbox", lambda config: Session())
    monkeypatch.setattr(batch_workflow, "BatchReviewPanel", Review)

    def execute(message, journal, store, decisions, session):
        attempted.append(message.conversation)
        message.last_error = "Synthetic failure"
        journal.save([message])
        raise LookupError("Synthetic failure")

    monkeypatch.setattr(batch_workflow, "execute_message", execute)
    assert batch_workflow.process_invoice_batch(settings, 30, False, 3, resume=True) == 1
    assert attempted == ([] if cancel else ["TEST-1"])
    assert [result["failed"] for result in finished] == ([] if cancel else [True])
    assert journal.load()[1].state == "approved"
    assert workbook.path.read_bytes() == original
    assert closed == [True]


@pytest.mark.parametrize("flag", ["--process-invoice-batch", "--resume-invoice-batch"])
def test_cli_routes_batch_modes(monkeypatch, tmp_path, flag):
    from mail_invoices import main

    settings = MailSettings("11111111-2222-3333-4444-555555555555", tmp_path / "book", tmp_path, "Hoja1", 20)
    monkeypatch.setattr(main, "load_settings", lambda path: settings)
    monkeypatch.setattr("sys.argv", ["mail-invoices", flag, "--batch-size", "2", "--days", "7", "--no-model"])
    calls = []
    monkeypatch.setattr(
        batch_workflow, "process_invoice_batch",
        lambda *args, **kw: calls.append((args, kw)) or 0,
    )
    assert main.main() == 0
    assert calls == [((settings, 7, False, 2), {"resume": flag == "--resume-invoice-batch", "lan": False})]
    monkeypatch.setattr("sys.argv", ["mail-invoices", flag, "--lan"])
    assert main.main() == 0
    assert calls[-1][1]["lan"] is True


def test_cli_opens_only_batches_to_the_network(monkeypatch):
    from mail_invoices import main

    monkeypatch.setattr("sys.argv", ["mail-invoices", "--classify-invoices", "--lan"])
    with pytest.raises(SystemExit) as error:
        main.main()
    assert error.value.code == 2


@pytest.mark.parametrize("size", [0, 21])
def test_cli_rejects_unsafe_batch_sizes(monkeypatch, size):
    from mail_invoices import main

    monkeypatch.setattr("sys.argv", ["mail-invoices", "--process-invoice-batch", "--batch-size", str(size)])
    with pytest.raises(SystemExit) as error:
        main.main()
    assert error.value.code == 2


def test_an_excluded_sender_is_no_longer_shown_unless_already_approved():
    from dataclasses import replace as copy

    stale = copy(pending("RECIBO"), sender="invoice+statements@mail.anthropic.com", errors=["El PDF no se reconoce como factura"])
    running = copy(approved("APROBADO"), sender="invoice+statements@mail.anthropic.com")
    ready = pending("READY")
    active = batch_workflow._active_messages([stale, running, ready], 5, ("invoice+statements@mail.anthropic.com",))
    assert active == [running, ready]


# ---------------------------------------------------------------- persistence and orchestration limits


def test_only_dates_and_decimals_are_persisted_as_text(stores):
    from mail_invoices import batch_state

    assert batch_state._json_default(date(2026, 1, 2)) == "2026-01-02"
    with pytest.raises(TypeError, match="Valor no admitido para guardar"):
        batch_state._json_default(object())


def test_a_message_without_identity_or_with_too_many_invoices_is_refused():
    raw = {"conversation": "", "sender": "a@b.example", "subject": "Factura", "errors": [], "review_items": []}
    with pytest.raises(ValueError, match="identificador de conversación estable"):
        BatchMessage.from_report(raw)
    many = {**raw, "conversation": "TEST", "review_items": pending().items * 11,
            "classification_context": asdict(pending().context)}
    assert "Mas de 10 facturas" in BatchMessage.from_report(many).errors[-1]


def test_an_invalid_state_is_never_persisted(stores):
    journal, _, _ = stores
    for message in (replace(pending(), conversation=""), replace(pending(), state="inventado")):
        with pytest.raises(ValueError, match="Conversación o estado guardado inválido"):
            journal.save([message])
    assert journal.load() == []


def test_a_cleanup_that_would_delete_other_records_changes_nothing(tmp_path):
    from mail_invoices import batch_cleanup

    journal = BatchStateStore(tmp_path / "state.sqlite3", "test")
    journal.save([pending("TEST-1")])
    plan = batch_cleanup.CleanupPlan(archived=[("test", "TEST-1"), ("test", "NO-EXISTE")])
    before = journal.load()
    with pytest.raises(ValueError, match="no borró exactamente"):
        batch_cleanup.apply_cleanup(journal.path, plan, batch_cleanup.datetime.now())
    assert journal.load() == before


def test_a_registered_message_moves_only_to_a_folder_that_still_exists(stores, monkeypatch):
    journal, workbook, decisions = stores
    message = approved()
    workbook.record(message.invoices)
    message.state = "registered"
    journal.save([message])
    monkeypatch.setattr(batch_workflow, "discover_folders", lambda mailbox: [SimpleNamespace(path="Hogar")])
    monkeypatch.setattr(batch_workflow, "move_registered_message", lambda *a, **kw: pytest.fail("Move attempted"))
    with pytest.raises(LookupError, match="ya no existe"):
        batch_workflow.execute_message(message, journal, workbook, decisions, SimpleNamespace())
    assert journal.load()[0].last_error.startswith("La carpeta aprobada ya no existe")
    message.folder = None
    with pytest.raises(ValueError):
        batch_workflow.execute_message(message, journal, workbook, decisions, SimpleNamespace())


def test_an_uncertain_move_stays_uncertain_when_excel_does_not_match(stores, monkeypatch):
    journal, workbook, decisions = stores
    message = replace(approved(), state="moving")
    monkeypatch.setattr(batch_workflow, "verify_destination", lambda *a: pytest.fail("Verified without Excel"))
    with pytest.raises(ValueError, match="no coincide"):
        batch_workflow.execute_message(message, journal, workbook, decisions, SimpleNamespace())
    assert message.state == "moving"


@pytest.mark.parametrize("size", [0, batch_workflow.MAX_BATCH + 1])
def test_a_batch_size_out_of_range_stops_before_the_mailbox(tmp_path, monkeypatch, size):
    settings = MailSettings("11111111-2222-3333-4444-555555555555", tmp_path / "book.xlsx", tmp_path, "Hoja1", 3)
    monkeypatch.setattr(batch_workflow, "open_mailbox", lambda config: pytest.fail("Mailbox opened"))
    with pytest.raises(ValueError, match="entre 1 y"):
        batch_workflow.process_invoice_batch(settings, 30, False, size)


def test_messages_without_identity_are_reported_and_known_work_is_kept(stores, monkeypatch, tmp_path, capsys):
    journal, workbook, _ = stores
    settings = MailSettings("11111111-2222-3333-4444-555555555555", workbook.path, tmp_path, "Hoja1", 3)
    journal = BatchStateStore(journal.path, batch_scope(settings))
    monkeypatch.setattr(batch_workflow, "batch_state_path", lambda: journal.path)
    monkeypatch.setattr(batch_workflow, "open_mailbox", lambda config: nullcontext(SimpleNamespace()))
    unnamed = {"conversation": "", "errors": ["Sin identificador"]}
    monkeypatch.setattr(batch_workflow, "simulate_classification", lambda *a, **kw: {"messages": [unnamed]})
    assert batch_workflow.process_invoice_batch(settings, 30, False, 3) == 1
    output = capsys.readouterr()
    assert '"untracked_errors"' in output.out and "No hay correos pendientes" in output.out
    assert "1 correo sin identificador" in output.err

    journal.save([approved("TEST-1")])
    again = {
        "conversation": "TEST-1", "sender": pending().sender, "subject": pending().subject, "errors": [],
        "review_items": pending().items, "classification_context": asdict(pending().context),
    }
    monkeypatch.setattr(batch_workflow, "simulate_classification", lambda *a, **kw: {"messages": [again]})
    monkeypatch.setattr(batch_workflow, "discover_folders", lambda mailbox: [SimpleNamespace(path="Salud")])

    class Closed:
        def __init__(self, *args, **kwargs):
            pass

        def run(self):
            return False
    monkeypatch.setattr(batch_workflow, "BatchReviewPanel", Closed)
    assert batch_workflow.process_invoice_batch(settings, 30, False, 3) == 1
    assert journal.load()[0].state == "approved"  # reading it again never replaced the approval


def test_the_review_window_stops_its_panel_when_nothing_was_approved(stores, tmp_path):
    journal, workbook, _ = stores
    settings = MailSettings("11111111-2222-3333-4444-555555555555", workbook.path, tmp_path, "Hoja1", 3)
    window = batch_workflow.BatchReviewPanel([pending()], ["Salud"], settings, journal, None)
    calls = []

    class Panel:
        def run(self):
            return False

        def stop(self):
            calls.append("stop")

        def executing(self):
            calls.append("executing")

        def finish(self, result):
            calls.append(("finish", result))

    window.panel._server.server_close()
    window.panel = Panel()
    assert window.run() is False
    window.executing()
    window.finish({"summary": "x"})
    assert calls == ["stop", "executing", ("finish", {"summary": "x"})]


@pytest.mark.parametrize("state, text", [
    ("moved", "archivado y verificado"),
    ("pending", "pendiente de aprobación"),
    ("registered", "registrado en Excel; falta archivar"),
    ("unknown", "unknown"),
])
def test_progress_names_each_state_in_spanish(state, text):
    assert batch_workflow._state_text(state) == text


def test_only_a_pending_message_can_be_forgotten(stores):
    journal, _, _ = stores
    journal.save([pending("TEST-1"), approved("TEST-2")])
    with pytest.raises(ValueError, match="pendiente de aprobación"):
        journal.forget_pending("TEST-2")
    journal.forget_pending("TEST-1")
    journal.forget_pending("TEST-9")  # already gone: nothing to do
    assert [message.conversation for message in journal.load()] == ["TEST-2"]


class WhereIs:
    """A mailbox that only answers where each message is now; it can move nothing."""

    def __init__(self, folders):
        self.folders, self.asked = folders, []

    def inbox_id(self):
        return "id-inbox"

    def folder_of(self, identifier):
        self.asked.append(identifier)
        return self.folders[identifier]


def test_pending_messages_moved_or_deleted_in_outlook_leave_the_batch(stores, capsys):
    journal, _, _ = stores
    saved = [pending("MOVED"), pending("DELETED"), pending("OLD"), pending("SEEN"), approved("APPROVED")]
    journal.save(saved)
    stored = {message.conversation: message for message in saved}
    mailbox = WhereIs({"MOVED": "id-salud", "DELETED": None, "OLD": "id-inbox"})
    batch_workflow._forget_pending_out_of_inbox(stored, {"SEEN"}, mailbox, journal)
    # Only pending messages the search missed are looked up; one still in the inbox stays.
    assert mailbox.asked == ["MOVED", "DELETED", "OLD"]
    assert set(stored) == {"OLD", "SEEN", "APPROVED"}
    assert {message.conversation for message in journal.load()} == {"OLD", "SEEN", "APPROVED"}
    assert "2 pendientes quitados" in capsys.readouterr().err


def test_pending_messages_still_in_the_inbox_stay_without_a_notice(stores, capsys):
    journal, _, _ = stores
    stored = {"OLD": pending("OLD")}
    journal.save(list(stored.values()))
    batch_workflow._forget_pending_out_of_inbox(stored, set(), WhereIs({"OLD": "id-inbox"}), journal)
    assert set(stored) == {"OLD"} and [message.conversation for message in journal.load()] == ["OLD"]
    assert capsys.readouterr().err == ""


def test_without_missing_pending_messages_the_mailbox_is_not_asked(stores):
    journal, _, _ = stores
    stored = {"SEEN": pending("SEEN"), "APPROVED": approved("APPROVED")}

    class NoLookups:
        def inbox_id(self):
            pytest.fail("Mailbox asked")
    batch_workflow._forget_pending_out_of_inbox(stored, {"SEEN"}, NoLookups(), journal)
    assert set(stored) == {"SEEN", "APPROVED"}


def test_a_batch_run_drops_a_pending_message_moved_in_outlook(stores, monkeypatch, tmp_path):
    journal, workbook, _ = stores
    settings = MailSettings("11111111-2222-3333-4444-555555555555", workbook.path, tmp_path, "Hoja1", 3)
    journal = BatchStateStore(journal.path, batch_scope(settings))
    journal.save([pending("RECIBO")])
    monkeypatch.setattr(batch_workflow, "batch_state_path", lambda: journal.path)
    monkeypatch.setattr(batch_workflow, "open_mailbox", lambda config: nullcontext(WhereIs({"RECIBO": "id-otra"})))
    monkeypatch.setattr(batch_workflow, "simulate_classification", lambda *a, **kw: {"messages": []})
    monkeypatch.setattr(batch_workflow, "BatchReviewPanel", lambda *a, **kw: pytest.fail("Panel opened"))
    assert batch_workflow.process_invoice_batch(settings, 30, False, 3) == 0
    assert journal.load() == []


class BatchGmail:
    """Gmail client double behind the real allow-list; applies the one allowed move."""

    def __init__(self):
        self.labels = ["INBOX"]
        self.posts = []

    def get_json(self, url, params=None):
        from mail_invoices.gmail_mailbox import validate_gmail_request
        validate_gmail_request("GET", url, None)
        if url.endswith("/labels"):
            return {"labels": [{"id": "Label_7", "name": "Salud", "type": "user"}]}
        headers = [{"name": "From", "value": "sender@example.invalid"}, {"name": "Subject", "value": "Factura TEST-1"}]
        return {"id": "m1", "labelIds": list(self.labels), "payload": {"headers": headers, "mimeType": "application/pdf"}}

    def post_json(self, url, payload):
        from mail_invoices.gmail_mailbox import validate_gmail_request
        validate_gmail_request("POST", url, payload)
        self.posts.append(payload)
        self.labels = [label for label in self.labels if label not in payload["removeLabelIds"]] + payload["addLabelIds"]
        return {"id": "m1"}

    def close(self):
        pass


def test_batch_moves_an_approved_message_through_a_gmail_mailbox(stores, monkeypatch, tmp_path):
    from mail_invoices import gmail_mailbox, mailbox
    from shared import gmail_auth

    journal, workbook, decisions = stores
    fake = BatchGmail()
    monkeypatch.setattr(gmail_auth, "silent_token", lambda path, scope: lambda: "token")
    monkeypatch.setattr(gmail_mailbox, "InvoiceGmailClient", lambda token: fake)
    monkeypatch.setattr(batch_workflow, "discover_folders", mailbox.discover_folders)
    monkeypatch.setattr(batch_workflow, "verify_unchanged", mailbox.verify_unchanged)
    settings = MailSettings(
        "x", tmp_path / "b.xlsx", tmp_path, "Hoja1", 1, provider="gmail", gmail_client_secrets=tmp_path / "s.json",
    )
    message = replace(approved(), conversation="m1")
    journal.save([message])
    with mailbox.open_mailbox(settings) as opened:
        with pytest.raises(ValueError, match="registro verificado"):
            mailbox.move_registered_message(
                opened, {"conversation": "m1", "sender": "sender@example.invalid", "subject": "Factura TEST-1", "eligible": True},
                "Salud", approved=False,
            )
        assert fake.posts == []
        batch_workflow.execute_message(message, journal, workbook, decisions, opened)
    assert fake.posts == [{"addLabelIds": ["Label_7"], "removeLabelIds": ["INBOX"]}]
    assert journal.load()[0].state == "moved"
    book = load_workbook(workbook.path)
    try:
        written = [row for row in book["Hoja1"].iter_rows(min_row=3, min_col=2, max_col=6, values_only=True)]
    finally:
        book.close()
    invoice = message.invoices[0]
    assert written == [(invoice.company, invoice.legal_name, written[0][2], invoice.amount, invoice.number)]
    assert written[0][2].date() == invoice.issued
