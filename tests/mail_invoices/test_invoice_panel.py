"""Invoice review panel: approval rules, local server and the page in a real browser.

Only synthetic workbooks, messages and PDFs in temporary folders are used.
"""
from __future__ import annotations

import json
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date
from decimal import Decimal

import httpx
import pytest
from openpyxl import Workbook
from playwright.sync_api import expect

from mail_invoices import batch_review as br
from mail_invoices.batch_state import BatchMessage, BatchStateStore
from mail_invoices.classification_decisions import ClassificationDecisionStore
from mail_invoices.documents import InvoiceCandidate
from mail_invoices.folders import IncomingMessage
from mail_invoices.review import ReviewItem
from mail_invoices.review_server import ReviewPanel
from mail_invoices.settings import MailSettings
from mail_invoices.workbook import InvoiceWorkbook, ReviewedInvoice
from shared.local_panel import remote_device
from tests.page_checks import assert_readable

# One client for every request: building one per call costs about 0.15 s on Windows.
HTTP = httpx.Client(trust_env=False)

CLIENT_ID = "11111111-2222-3333-4444-555555555555"
FOLDERS = ["Salud", "Hogar/Servicios"]


def candidate(number: str, source: str = "classification-1/FE.xml") -> InvoiceCandidate:
    return InvoiceCandidate(
        source, "digest", number, "Proveedor SAS", date(2026, 11, 10), Decimal("119000"), "COP", method="xml",
    )


def message(identity: str = "m1", numbers=("FE-1", "FE-2"), **changes) -> BatchMessage:
    items = [ReviewItem(candidate(number), f"Factura {identity}") for number in numbers]
    base = BatchMessage(
        identity, "facturas@proveedor.example", f"Factura {identity}", items,
        IncomingMessage(
            "facturas@proveedor.example", f"Factura {identity}", "Proveedor SAS", "Cuerpo",
            tuple({"supplier": "Proveedor SAS", "descriptions": "Consulta", "evidence": ""} for _ in numbers),
        ),
        folder="Salud", reason="historial del proveedor",
    )
    return replace(base, **changes)


def fields(number: str, **changes) -> dict:
    values = {
        "company": "Proveedor", "legal_name": "Proveedor SAS", "issued": "2026-11-10",
        "amount": "119000", "number": number, "currency": "COP",
    }
    return {**values, **changes}


@pytest.fixture
def book(tmp_path) -> InvoiceWorkbook:
    path = tmp_path / "book.xlsx"
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Hoja1"
    for column, header in enumerate(("Empresa", "Razón Social", "Fecha", "Valor"), 2):
        sheet.cell(2, column, header)
    workbook.save(path)
    workbook.close()
    return InvoiceWorkbook(path, tmp_path / "backups")


@pytest.fixture
def journal(tmp_path) -> BatchStateStore:
    return BatchStateStore(tmp_path / "state.sqlite3", "test")


def submission(*messages, approver="Santi", legacy=None) -> dict:
    return {"approver": approver, "messages": list(messages), "legacy": legacy or {}}


# ---------------------------------------------------------------- approval rules


def test_an_approval_saves_the_whole_message_before_any_side_effect(book, journal):
    messages = [message()]
    original = book.path.read_bytes()
    staged = br.approve_batch(messages, FOLDERS, journal, book, submission(
        {"id": "m1", "folder": "Hogar/Servicios", "invoices": [fields("FE-1"), fields("FE-2", company="Otra")]},
    ))
    [saved] = journal.load()
    assert staged[0] is messages[0] and saved.state == "approved"
    assert (saved.folder, saved.approver) == ("Hogar/Servicios", "Santi")
    assert [invoice.company for invoice in saved.invoices] == ["Proveedor", "Otra"]
    assert saved.approved_at.endswith("+00:00")
    assert book.path.read_bytes() == original and not book.backup_dir.exists()  # Excel untouched


def test_an_approval_from_a_paired_device_records_the_device(book, journal):
    token = remote_device.set("Celular")
    try:
        br.approve_batch([message()], FOLDERS, journal, book, submission(
            {"id": "m1", "folder": "Salud", "invoices": [fields("FE-1"), fields("FE-2")]},
        ))
    finally:
        remote_device.reset(token)
    saved = journal.load()[0]
    assert (saved.approver, saved.approved_device) == ("Santi", "Celular")
    view = br.refresh_view({"messages": [{"id": "m1", "folder": ""}]}, [saved])
    assert view["messages"][0]["approved_device"] == "Celular"


def test_an_approver_name_cannot_pass_for_a_paired_device(book, journal):
    # The device comes only from the paired session, never from what the person types.
    br.approve_batch([message()], FOLDERS, journal, book, {
        **submission({"id": "m1", "folder": "Salud", "invoices": [fields("FE-1"), fields("FE-2")]}),
        "approver": "Santi (desde Celular)",
    })
    saved = journal.load()[0]
    assert (saved.approver, saved.approved_device) == ("Santi (desde Celular)", "")


@pytest.mark.parametrize("chosen,approver,error", [
    ([], "Santi", "al menos un correo"),
    ([{"id": "m1", "folder": "Salud", "invoices": [fields("FE-1"), fields("FE-2")]}], "  ", "quién aprueba"),
    ([{"id": "m1", "folder": "No existe", "invoices": [fields("FE-1"), fields("FE-2")]}], "Santi", "carpeta existente"),
    ([{"id": "m1", "folder": "Salud", "invoices": [fields("FE-1")]}], "Santi", "todas las facturas"),
    ([{"id": "m1", "folder": "Salud", "invoices": [fields("FE-1"), fields("FE-2", amount="cero")]}], "Santi", "valor"),
    ([{"id": "otro", "folder": "Salud", "invoices": []}], "Santi", "desconocido"),
    ([{"id": [], "folder": "Salud", "invoices": []}], "Santi", "desconocido"),
])
def test_incomplete_approvals_save_nothing(book, journal, chosen, approver, error):
    with pytest.raises(ValueError, match=error):
        br.approve_batch([message()], FOLDERS, journal, book, submission(*chosen, approver=approver))
    assert journal.load() == []


def test_one_invalid_message_blocks_the_whole_batch(book, journal):
    messages = [message("m1"), message("m2")]
    with pytest.raises(ValueError):
        br.approve_batch(messages, FOLDERS, journal, book, submission(
            {"id": "m1", "folder": "Salud", "invoices": [fields("FE-1"), fields("FE-2")]},
            {"id": "m2", "folder": "", "invoices": [fields("FE-1"), fields("FE-2")]},
        ))
    assert journal.load() == [] and all(m.state == "pending" for m in messages)


def test_messages_with_errors_or_in_progress_cannot_be_approved(book, journal):
    for blocked in (message(errors=["Adjunto ilegible"]), message(state="registered")):
        with pytest.raises(ValueError, match="no se puede aprobar"):
            br.approve_batch([blocked], FOLDERS, journal, book, submission(
                {"id": "m1", "folder": "Salud", "invoices": [fields("FE-1"), fields("FE-2")]},
            ))


def test_previous_approvals_resume_without_a_new_selection(book, journal):
    previous = message(state="approved")
    assert br.approve_batch([previous], FOLDERS, journal, book, submission(approver="")) == []


def test_a_historical_match_needs_an_explicit_decision(book, journal, monkeypatch):
    monkeypatch.setattr(book, "legacy_matches", lambda invoice: (7,) if invoice.number == "FE-2" else ())
    chosen = {"id": "m1", "folder": "Salud", "invoices": [fields("FE-1"), fields("FE-2")]}
    with pytest.raises(br.LegacyDecisionRequired) as asked:
        br.approve_batch([message()], FOLDERS, journal, book, submission(chosen))
    assert [(q.key, q.row, q.number) for q in asked.value.questions] == [("m1#1", 7, "FE-2")]
    assert journal.load() == []
    br.approve_batch([message()], FOLDERS, journal, book, submission(chosen, legacy={"m1#1": "link"}))
    assert journal.load()[0].invoices[1].legacy_row == 7
    br.approve_batch([message()], FOLDERS, journal, book, submission(chosen, legacy={"m1#1": "new"}))
    assert journal.load()[0].invoices[1].confirmed_new is True


def test_an_ambiguous_historical_match_stops(book, journal, monkeypatch):
    monkeypatch.setattr(book, "legacy_matches", lambda invoice: (4, 9))
    with pytest.raises(ValueError, match="varias filas"):
        br.approve_batch([message()], FOLDERS, journal, book, submission(
            {"id": "m1", "folder": "Salud", "invoices": [fields("FE-1"), fields("FE-2")]},
        ))


def test_a_blocked_message_is_approved_again_with_its_corrections(book, journal):
    blocked = message(state="blocked", last_error="Conflicto de empresa", approver="Antes")
    br.approve_batch([blocked], FOLDERS, journal, book, submission(
        {"id": "m1", "folder": "Salud", "invoices": [fields("FE-1", company="Corregida"), fields("FE-2")]},
    ))
    [saved] = journal.load()
    assert (saved.state, saved.last_error, saved.approver) == ("approved", "", "Santi")
    assert saved.invoices[0].company == "Corregida"


# ---------------------------------------------------------------- what the panel shows


def settings(tmp_path, book) -> MailSettings:
    return MailSettings(CLIENT_ID, book.path, book.backup_dir, "Hoja1", 3, approver="Santi")


def test_the_batch_view_offers_documents_and_hints_but_no_paths(tmp_path, book):
    run = tmp_path / "run"
    (run / "classification-1").mkdir(parents=True)
    (run / "classification-1" / "FE.pdf").write_bytes(b"%PDF-1.4 sintetico")
    (run / "classification-1" / "FE.xml").write_bytes(b"<xml/>")
    view, pdfs = br.batch_view([message(numbers=("FE-1",))], FOLDERS, settings(tmp_path, book), run, book)
    [shown] = view["messages"]
    invoice = shown["invoices"][0]
    assert shown["selectable"] and shown["editable"] and shown["state_text"] == "Pendiente de aprobación"
    assert invoice["values"]["company"] == "Proveedor SAS" and invoice["company_hint"] == "legal_name"
    assert pdfs[invoice["pdf"]] == (run / "classification-1" / "FE.pdf").resolve()
    assert str(run) not in json.dumps(view)  # the page gets a token, never a path


def test_progress_and_result_follow_the_messages(tmp_path, book):
    messages = [message("m1"), message("m2")]
    view, _ = br.batch_view(messages, FOLDERS, settings(tmp_path, book), None, book)
    messages[0].state = "moved"
    messages[1].state, messages[1].last_error = "blocked", "Excel abierto"
    refreshed = br.refresh_view(view, messages)
    assert [m["state_text"] for m in refreshed["messages"]] == ["Archivado y verificado", "Bloqueado: requiere una nueva aprobación"]
    assert br.batch_result(messages, True)["summary"] == (
        "1 archivado y verificado; 1 bloqueado, que requiere una nueva aprobación"
    )


def test_the_result_tells_each_outcome_apart():
    states = ["moved", "approved", "registered", "blocked", "pending", "pending"]
    messages = [message(f"m{index}", state=state) for index, state in enumerate(states)]
    assert br.batch_result(messages, True)["summary"] == (
        "1 archivado y verificado; 2 aprobados sin terminar, que se retoman con invoices -Resume; "
        "1 bloqueado, que requiere una nueva aprobación; 2 sin seleccionar"
    )


def test_classification_saves_only_confirmed_examples(tmp_path):
    store = ClassificationDecisionStore(tmp_path / "decisions.sqlite3")
    context = {"sender": "a@b.example", "subject": "Factura", "supplier": "Proveedor", "body": "Cuerpo", "invoices": []}
    report = {"folders": FOLDERS, "messages": [
        {"subject": "Factura", "sender": "a@b.example", "errors": [], "eligible": True, "folder": "Salud",
         "invoices": [{"number": "FE-1", "status": "registered"}], "classification_context": context},
        {"subject": "", "sender": "c@d.example", "errors": ["Sin adjuntos"], "eligible": False, "folder": None, "invoices": []},
    ]}
    view = br.classification_view(report, store.path, "Santi")
    assert [m["confirmable"] for m in view["messages"]] == [True, False]
    assert view["messages"][0]["invoices"][0]["status"] == "Registrada en Excel"
    assert br.save_classification(report, store, {"approver": "Santi", "confirmed": [{"id": "0", "folder": "Salud"}]}) == 1
    assert store.load()[0].folder == "Salud" and report["messages"][0]["confirmed_folder"] == "Salud"
    with pytest.raises(ValueError, match="contexto"):
        br.save_classification(report, store, {"approver": "Santi", "confirmed": [{"id": "1", "folder": "Salud"}]})
    br.record_reviewed_folders(report, {"0": "Hogar/Servicios", "1": "Inventada"})
    assert [m["reviewed_folder"] for m in report["messages"]] == ["Hogar/Servicios", None]


# ---------------------------------------------------------------- local server


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def started(view=None, actions=None, pdfs=None, clock=None) -> ReviewPanel:
    panel = ReviewPanel(
        view or (lambda: {"mode": "batch", "messages": []}), actions or {}, pdfs,
        open_browser=lambda url: None, clock=clock or Clock(),
    )
    panel.start()
    return panel


def post(panel, path, body, **headers):
    base = {"Origin": panel.url.rstrip("/"), "X-CSRF-Token": panel._csrf, "Content-Type": "application/json"}
    return HTTP.post(panel.url + path.lstrip("/"), content=json.dumps(body), headers={**base, **headers})


def test_the_server_answers_only_loopback_requests_with_its_token(tmp_path):
    panel = started(actions={"/api/approve": lambda raw: {"finish": True}})
    try:
        page = HTTP.get(panel.url)
        assert page.status_code == 200 and "Facturas" in page.text
        assert "default-src 'none'" in page.headers["Content-Security-Policy"]
        assert HTTP.get(panel.url + "api/view", headers={"Host": "evil.example"}).status_code == 403
        assert post(panel, "/api/approve", {}, **{"X-CSRF-Token": "otro"}).status_code == 403
        assert post(panel, "/api/approve", {}, Origin="http://evil.example").status_code == 403
        assert HTTP.post(panel.url + "api/approve", content="{}", headers={
            "Origin": panel.url.rstrip("/"), "X-CSRF-Token": panel._csrf, "Content-Type": "text/plain",
        }).status_code == 403
        assert post(panel, "/api/desconocida", {}).status_code == 404
        assert not panel._decided.is_set()
    finally:
        panel.stop()


def test_rejected_requests_with_a_body_always_get_their_403():
    # The body of a rejected request is read and dropped: otherwise Windows can reset the
    # connection and the client sees a network error instead of the refusal.
    panel = started(actions={"/api/approve": lambda raw: {"finish": True}})
    try:
        with httpx.Client(trust_env=False) as client:
            headers = {"Origin": "http://evil.example", "X-CSRF-Token": panel._csrf, "Content-Type": "application/json"}
            body = json.dumps({"relleno": "x" * 20000})
            statuses = [
                client.post(panel.url + "api/approve", content=body, headers=headers).status_code
                for _ in range(300)
            ]
        assert statuses == [403] * 300
        assert not panel._decided.is_set()
    finally:
        panel.stop()


def test_an_approval_ends_the_review_and_later_actions_are_refused():
    panel = started(actions={"/api/approve": lambda raw: {"finish": True}})
    try:
        assert post(panel, "/api/approve", {"x": 1}).json() == {"ok": True}
        assert panel.wait_for_decision(poll=0.01) is True
        assert post(panel, "/api/approve", {"x": 1}).status_code == 409
        panel.executing()
        assert HTTP.get(panel.url + "api/view").json()["phase"] == "executing"
        assert post(panel, "/api/approve", {"x": 1}).status_code == 409
    finally:
        panel.stop()


@pytest.mark.parametrize("first_action,second_action", [
    ("/api/approve", "/api/approve"), ("/api/approve", "/api/close"),
    ("/api/approve", "timeout"), ("/api/close", "/api/approve"),
])
def test_the_first_panel_action_wins_over_a_later_action_or_timeout(
    book, journal, monkeypatch, first_action, second_action,
):
    entered, attempted, release = threading.Event(), threading.Event(), threading.Event()
    messages = [message()]
    approvals = []

    def approve(raw):
        approvals.append(raw)
        if first_action == "/api/approve":
            entered.set()
            assert release.wait(10), "Approval was not released"
        br.approve_batch(messages, FOLDERS, journal, book, raw)
        return {"finish": True}

    def close(raw):
        if first_action == "/api/close":
            entered.set()
            assert release.wait(10), "Close was not released"
        return {}

    panel = started(actions={"/api/approve": approve, "/api/close": close})
    handler = panel._server.RequestHandlerClass
    read_json = handler.read_json

    def read_marked_request(self):
        raw = read_json(self)
        if raw.get("request") == "second":
            attempted.set()
        return raw

    def timeout():
        attempted.set()
        panel._decide(False, "Se agotó el tiempo de revisión.")

    monkeypatch.setattr(handler, "read_json", read_marked_request)
    chosen = submission({"id": "m1", "folder": "Salud", "invoices": [fields("FE-1"), fields("FE-2")]})
    original = book.path.read_bytes()
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(post, panel, first_action, chosen)
            try:
                assert entered.wait(10)
                second = pool.submit(timeout) if second_action == "timeout" else pool.submit(
                    post, panel, second_action, {**chosen, "request": "second"},
                )
                assert attempted.wait(10)
            finally:
                release.set()
            assert first.result(timeout=10).status_code == 200
            answer = second.result(timeout=10)
            if second_action != "timeout":
                assert answer.status_code == 409
        approved = first_action == "/api/approve"
        assert len(approvals) == int(approved)
        assert panel.wait_for_decision(poll=0.01) is approved
        if approved:
            assert panel.phase == "executing" and not panel._closed.is_set()
            assert journal.load()[0].state == "approved"
        else:
            assert panel.phase == "closed" and panel._closed.is_set()
            assert journal.load() == []
        assert book.path.read_bytes() == original and not book.backup_dir.exists()
    finally:
        panel.stop()


def test_validation_errors_and_their_details_reach_the_page():
    def approve(raw):
        error = ValueError("Decide cada posible duplicado")
        error.payload = {"legacy": [{"key": "m1#0", "row": 7}]}
        raise error

    panel = started(actions={"/api/approve": approve})
    try:
        answer = post(panel, "/api/approve", {"x": 1})
        assert answer.status_code == 400
        assert answer.json() == {"error": "Decide cada posible duplicado", "legacy": [{"key": "m1#0", "row": 7}]}
        assert not panel._decided.is_set()
        assert post(panel, "/api/close", {}).status_code == 200
        assert panel.wait_for_decision(poll=0.01) is False
    finally:
        panel.stop()


def test_closing_the_panel_or_its_tab_never_approves():
    clock = Clock()
    panel = started(clock=clock, actions={"/api/approve": lambda raw: {"finish": True}})
    try:
        assert post(panel, "/api/close", {"folders": {}}).json() == {"ok": True}
        assert panel.wait_for_decision(poll=0.01) is False
        assert panel.result["message"].startswith("Cerraste el panel")
        assert post(panel, "/api/approve", {}).status_code == 409
    finally:
        panel.stop()
    panel = started(clock=clock)
    try:
        HTTP.get(panel.url + "api/view")  # the page checked in once, then the tab was closed
        clock.now += 1000
        assert panel.wait_for_decision(poll=0.01) is False
        assert "sin aprobar" in panel.result["message"]
    finally:
        panel.stop()


def test_pdfs_are_served_only_by_their_token(tmp_path):
    pdf = tmp_path / "factura.pdf"
    pdf.write_bytes(b"%PDF-1.4 sintetico")
    panel = started(pdfs={"abc": pdf})
    try:
        shown = HTTP.get(panel.url + "api/pdf/abc")
        assert shown.status_code == 200 and shown.content == pdf.read_bytes()
        assert shown.headers["Content-Type"] == "application/pdf"
        assert "sandbox" not in shown.headers["Content-Security-Policy"]
        assert HTTP.get(panel.url + "api/pdf/otro").status_code == 404
        assert HTTP.get(panel.url + "api/pdf/..%2Ffactura.pdf").status_code == 404
    finally:
        panel.stop()


def test_finishing_waits_for_the_page_to_close_the_panel():
    panel = started()
    threading.Timer(0.2, lambda: post(panel, "/api/close", {})).start()
    HTTP.get(panel.url + "api/view")
    panel.finish({"summary": "1 archivado y verificado"}, poll=0.05)
    with pytest.raises(httpx.HTTPError):
        HTTP.get(panel.url + "api/view", timeout=1)


# ---------------------------------------------------------------- the page in a browser


def test_the_page_requires_a_complete_approval_and_shows_progress(tmp_path, book, journal, new_page):
    messages = [message("m1"), message("m2", errors=["Adjunto ilegible: FE.pdf"])]
    view, pdfs = br.batch_view(messages, FOLDERS, settings(tmp_path, book), None, book)
    approvals = []

    def approve(raw):
        approvals.append(raw)
        br.approve_batch(messages, FOLDERS, journal, book, raw)
        return {"finish": True}

    panel = started(view=lambda: br.refresh_view(view, messages), actions={"/api/approve": approve}, pdfs=pdfs)
    try:
        page = new_page()
        page.goto(panel.url)
        page.get_by_role("heading", name="Facturas por aprobar").wait_for()
        cards = page.locator("article.card")
        assert cards.count() == 2
        assert cards.nth(1).locator(".choose").is_disabled()  # extraction errors block it
        assert not cards.nth(0).locator(".choose").is_checked()  # nothing is preselected
        page.get_by_role("button", name="Aprobar y ejecutar").click()
        page.get_by_role("alert").get_by_text("Selecciona al menos un correo apto").wait_for()
        assert approvals == []

        cards.nth(0).locator(".choose").check()
        page.get_by_text("1 correo y 2 facturas seleccionados").wait_for()
        amount = cards.nth(0).get_by_label("Valor").first
        amount.fill("")
        page.get_by_role("button", name="Aprobar y ejecutar 1 correo").click()
        # With two invoices in the email, the error names the email and the invoice.
        page.get_by_role("link", name="Factura m1 · Factura 1 · Valor: Completa este dato.").wait_for()
        assert amount.get_attribute("aria-invalid") == "true" and approvals == []

        amount.fill("119.000")
        cards.nth(0).get_by_label("Carpeta destino").select_option("Hogar/Servicios")
        # The confirmation says where each email goes and for how much; cancelling approves nothing.
        asked = []
        page.once("dialog", lambda dialog: (asked.append(dialog.message), dialog.dismiss()))
        page.get_by_role("button", name="Aprobar y ejecutar 1 correo").click()
        page.wait_for_function("() => true")
        assert "• Factura m1 → Hogar/Servicios · 2 facturas · $ 238.000 COP" in asked[0]
        assert approvals == [] and journal.load() == []
        page.once("dialog", lambda dialog: dialog.accept())
        page.get_by_role("button", name="Aprobar y ejecutar 1 correo").click()
        page.get_by_text("Ejecutando el lote").wait_for()
        assert approvals[0]["messages"][0]["folder"] == "Hogar/Servicios"
        assert journal.load()[0].state == "approved"

        messages[0].state = "moved"
        panel.finish({"summary": "1 archivado y verificado", "failed": False}, wait=False)
    finally:
        panel._closed.set()


def test_an_invalid_invoice_is_named_in_the_refusal(book, journal):
    with pytest.raises(ValueError) as refused:
        br.approve_batch([message()], FOLDERS, journal, book, submission(
            {"id": "m1", "folder": "Salud", "invoices": [fields("FE-1"), fields("FE-2", currency="USD")]},
        ))
    assert str(refused.value).startswith("«Factura m1» · Factura 2: Solo se pueden guardar valores confirmados en COP")
    assert journal.load() == []


def test_select_ready_marks_only_clean_pending_emails(tmp_path, book, new_page):
    messages = [
        message("m1"),
        message("m2", state="blocked", last_error="Excel abierto"),
        message("m3", warnings=["El número de factura no aparece en el PDF"]),
    ]
    view, pdfs = br.batch_view(messages, FOLDERS, settings(tmp_path, book), None, book)
    panel = started(view=lambda: br.refresh_view(view, messages), pdfs=pdfs)
    try:
        page = new_page()
        page.goto(panel.url)
        page.get_by_role("heading", name="Facturas por aprobar").wait_for()
        page.get_by_role("button", name="Seleccionar correos aptos").click()
        cards = page.locator("article.card")
        assert [cards.nth(i).locator(".choose").is_checked() for i in range(3)] == [True, False, False]
        page.get_by_text("Se marcó 1 correo sin avisos; 2 correos con avisos o datos por completar quedan para marcar a mano.").wait_for()
        # A blocked email is still approved by choosing it explicitly.
        assert cards.nth(1).locator(".choose").is_enabled()
    finally:
        panel._closed.set()


def test_the_page_refuses_what_the_server_would_refuse_and_names_the_invoice(tmp_path, book, new_page):
    messages = [message("m1")]
    view, pdfs = br.batch_view(messages, FOLDERS, settings(tmp_path, book), None, book)
    approvals = []
    panel = started(view=lambda: br.refresh_view(view, messages), actions={"/api/approve": approvals.append}, pdfs=pdfs)
    try:
        page = new_page()
        page.goto(panel.url)
        page.get_by_role("heading", name="Facturas por aprobar").wait_for()
        card = page.locator("article.card").first
        card.locator(".choose").check()
        card.get_by_label("Moneda").nth(1).fill("USD")
        card.get_by_label("Valor").first.fill("1.2.3,4,5")
        page.get_by_role("button", name="Aprobar y ejecutar 1 correo").click()
        page.get_by_role("link", name="Factura m1 · Factura 2 · Moneda: Solo se registran facturas en COP.").wait_for()
        page.get_by_role("link", name=re.compile("^Factura m1 · Factura 1 · Valor: No se reconoce el valor")).wait_for()
        assert approvals == []
    finally:
        panel._closed.set()


def test_the_error_that_stops_the_batch_shows_on_its_card_and_in_the_result(tmp_path, book, new_page):
    messages = [message("m1"), message("m2")]
    view, pdfs = br.batch_view(messages, FOLDERS, settings(tmp_path, book), None, book)
    panel = started(view=lambda: br.refresh_view(view, messages), pdfs=pdfs)
    try:
        page = new_page()
        page.goto(panel.url)
        page.get_by_role("heading", name="Facturas por aprobar").wait_for()
        panel._decide(True)
        messages[0].state = "moved"
        messages[1].state, messages[1].last_error = "blocked", "Cierra el libro en Excel antes de aprobar un lote"
        with panel._lock:
            panel.phase = "done"
            panel.result = br.batch_result(messages, True)
        page.evaluate("poll()")
        card = page.locator("article.card").nth(1)
        expect(card.locator('[data-role="notes"]')).to_contain_text("Último error: Cierra el libro en Excel")
        status = page.locator("#status")
        expect(status).to_contain_text("1 bloqueado, que requiere una nueva aprobación")
        link = status.get_by_role("link", name="Factura m2: Cierra el libro en Excel antes de aprobar un lote")
        assert link.get_attribute("href") == "#t-m2"
    finally:
        panel.stop()


def test_unsupported_model_fields_are_named_as_in_the_form(tmp_path, book, new_page):
    item = ReviewItem(candidate("FE-1"), "Factura m1", rejected_model_fields=("amount", "issued"))
    messages = [message("m1", numbers=("FE-1",), items=[item])]
    view, pdfs = br.batch_view(messages, FOLDERS, settings(tmp_path, book), None, book)
    panel = started(view=lambda: br.refresh_view(view, messages), pdfs=pdfs)
    try:
        page = new_page()
        page.goto(panel.url)
        page.get_by_role("heading", name="Facturas por aprobar").wait_for()
        page.get_by_text("sin respaldo en el documento para: valor, fecha.", exact=False).wait_for()
        assert "amount" not in page.locator("article.card").inner_text()
    finally:
        panel.stop()


def test_closing_with_changes_asks_first(tmp_path, book, new_page):
    messages = [message("m1")]
    view, pdfs = br.batch_view(messages, FOLDERS, settings(tmp_path, book), None, book)
    panel = started(view=lambda: br.refresh_view(view, messages), pdfs=pdfs)
    try:
        page = new_page()
        page.goto(panel.url)
        page.get_by_role("heading", name="Facturas por aprobar").wait_for()
        page.locator("article.card .choose").check()
        asked = []
        page.once("dialog", lambda dialog: (asked.append(dialog.message), dialog.dismiss()))
        page.get_by_role("button", name="Cerrar sin ejecutar").click()
        page.wait_for_function("() => true")
        assert "Se descartan los cambios" in asked[0]
        assert not panel._closed.is_set() and page.locator("#bar").is_visible()
    finally:
        panel.stop()


def test_with_little_height_the_approval_bar_scrolls_with_the_page(tmp_path, book, new_page):
    messages = [message("m1")]
    view, pdfs = br.batch_view(messages, FOLDERS, settings(tmp_path, book), None, book)
    panel = started(view=lambda: br.refresh_view(view, messages), pdfs=pdfs)
    try:
        page = new_page(viewport={"width": 640, "height": 360})
        page.goto(panel.url)
        page.get_by_role("heading", name="Facturas por aprobar").wait_for()
        assert page.locator("#bar").evaluate("bar => getComputedStyle(bar).position") == "static"
        page.set_viewport_size({"width": 640, "height": 800})
        assert page.locator("#bar").evaluate("bar => getComputedStyle(bar).position") == "fixed"
    finally:
        panel.stop()


def test_a_panel_that_stopped_during_review_is_announced_in_spanish(new_page):
    panel = started()
    page = new_page()
    page.goto(panel.url)
    page.get_by_role("heading", name="Facturas por aprobar").wait_for()
    panel.stop()
    page.evaluate("poll()")
    page.get_by_text("No hay conexión con el panel local", exact=False).wait_for()
    assert page.get_by_text("Failed to fetch", exact=False).count() == 0


def test_a_batch_that_cannot_load_hides_the_actions_and_says_nothing_was_done(new_page):
    panel = started()
    try:
        page = new_page()
        page.route("**/api/view", lambda route: route.fulfill(
            status=500, content_type="application/json", body=json.dumps({"error": "Lote ilegible"}),
        ))
        page.goto(panel.url)
        page.get_by_text("No se aprobó ni se movió nada", exact=False).wait_for()
        assert page.locator("#bar").is_hidden() and page.locator("#select-ready").is_hidden()
        assert not panel.approved
    finally:
        panel.stop()


def test_a_refused_close_is_visible_and_does_not_claim_cancellation(new_page):
    panel = started()
    try:
        page = new_page()
        page.goto(panel.url)
        page.get_by_role("heading", name="Facturas por aprobar").wait_for()
        panel._decide(True)
        page.get_by_role("button", name="Cerrar sin ejecutar").click()
        page.get_by_role("alert").get_by_text("El lote ya fue aprobado", exact=False).wait_for()
        assert page.get_by_text("Panel cerrado sin ejecutar nada", exact=False).count() == 0
        assert panel.approved and not panel._closed.is_set()
    finally:
        panel.stop()


def test_closing_a_finished_batch_after_the_panel_stopped_is_not_an_error(new_page):
    panel = started()
    page = new_page()
    page.goto(panel.url)
    page.get_by_role("heading", name="Facturas por aprobar").wait_for()
    panel._decide(True)
    with panel._lock:
        panel.phase, panel.result = "done", {"summary": "1 archivado y verificado", "failed": False, "messages": []}
    page.evaluate("poll()")
    page.get_by_role("button", name="Cerrar panel").wait_for()
    panel.stop()  # the grace period ended: the page no longer reaches the panel
    page.get_by_role("button", name="Cerrar panel").click()
    page.get_by_text("Panel cerrado. Puedes cerrar esta pestaña.").wait_for()
    assert page.get_by_role("alert").get_by_text("Failed to fetch", exact=False).count() == 0


# ---------------------------------------------------------------- the panels the commands open


def drive(target, *args):
    """Run a command that opens a panel; return the thread, the panel URL and its token."""
    import time

    from mail_invoices import review_server

    urls = []
    thread = threading.Thread(target=target, args=args, daemon=True)
    original = review_server.webbrowser.open
    review_server.webbrowser.open = urls.append
    try:
        thread.start()
        deadline = time.monotonic() + 10
        while not urls and time.monotonic() < deadline:
            time.sleep(0.02)
    finally:
        review_server.webbrowser.open = original
    url = urls[0]
    csrf = HTTP.get(url + "api/view").json()["csrf"]
    return thread, url, csrf


def send(url, csrf, path, body):
    return HTTP.post(url + path.lstrip("/"), content=json.dumps(body), headers={
        "Origin": url.rstrip("/"), "X-CSRF-Token": csrf, "Content-Type": "application/json",
    })


def test_the_batch_panel_asks_for_legacy_decisions_then_approves(tmp_path, book, journal, monkeypatch):
    from mail_invoices.batch_workflow import BatchReviewPanel

    monkeypatch.setattr(InvoiceWorkbook, "legacy_matches", lambda self, invoice: (5,) if invoice.number == "FE-2" else ())
    messages = [message()]
    outcome = []
    panel_settings = settings(tmp_path, book)

    def review():
        outcome.append(BatchReviewPanel(messages, FOLDERS, panel_settings, journal, None).run())

    thread, url, csrf = drive(review)
    chosen = {"id": "m1", "folder": "Salud", "invoices": [fields("FE-1"), fields("FE-2")]}
    asked = send(url, csrf, "/api/approve", submission(chosen))
    assert asked.status_code == 400 and asked.json()["legacy"][0]["row"] == 5
    assert send(url, csrf, "/api/approve", submission(chosen, legacy={"m1#1": "new"})).json() == {"ok": True}
    thread.join(10)
    assert outcome == [True] and journal.load()[0].invoices[1].confirmed_new


def test_a_storage_failure_while_approving_is_reported_not_crashed(tmp_path, book, journal, monkeypatch):
    import sqlite3

    from mail_invoices.batch_workflow import BatchReviewPanel

    def broken(self, messages):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(BatchStateStore, "save", broken)
    panel = BatchReviewPanel([message()], FOLDERS, settings(tmp_path, book), journal, None)
    panel.panel._open_browser = lambda url: None
    panel.panel.start()
    try:
        csrf = HTTP.get(panel.panel.url + "api/view").json()["csrf"]
        answer = send(panel.panel.url, csrf, "/api/approve", submission(
            {"id": "m1", "folder": "Salud", "invoices": [fields("FE-1"), fields("FE-2")]},
        ))
        assert answer.status_code == 400 and "database is locked" in answer.json()["error"]
    finally:
        panel.panel.stop()


def test_the_classification_panel_saves_examples_and_records_the_folders(tmp_path):
    from mail_invoices import workflow

    store = ClassificationDecisionStore(tmp_path / "decisions.sqlite3")
    context = {"sender": "a@b.example", "subject": "Factura", "supplier": "Proveedor", "body": "Cuerpo", "invoices": []}
    report = {"folders": FOLDERS, "messages": [
        {"subject": "Factura", "sender": "a@b.example", "errors": [], "eligible": True, "folder": "Salud",
         "invoices": [], "classification_context": context},
    ]}
    thread, url, csrf = drive(workflow.review_classification, report, store, "Santi")
    saved = send(url, csrf, "/api/save-decisions", {"approver": "Santi", "confirmed": [{"id": "0", "folder": "Salud"}]})
    assert saved.json() == {"ok": True, "saved": 1}
    assert send(url, csrf, "/api/close", {"folders": {"0": "Hogar/Servicios"}}).json() == {"ok": True}
    thread.join(10)
    assert not thread.is_alive()
    assert report["messages"][0]["reviewed_folder"] == "Hogar/Servicios"
    assert store.load()[0].folder == "Salud"


MONEY_SAMPLES = [
    "119000", "119.000", "119,000", "1.234.567", "1,234,567", "1.234,56", "1,234.56", "$ 119.000",
    "119 000", "12,5", "12.50", "0,5", "007", "1.2,3.4", "1,23", "1.2345", "12.34.56", "abc", "",
    "1.234.56", "1,234,56", "-5", "1e3", "1\u00a0234,00",
]


def test_the_amount_preview_reads_values_exactly_as_the_server(new_page):
    from decimal import Decimal

    from mail_invoices.documents import DocumentError, parse_money

    panel = started()
    try:
        page = new_page()
        page.goto(panel.url)
        page.get_by_role("heading", name="Facturas por aprobar").wait_for()
        shown = page.evaluate("samples => samples.map(sample => parseMoney(sample))", MONEY_SAMPLES)
    finally:
        panel._closed.set()
    for sample, value in zip(MONEY_SAMPLES, shown):
        try:
            expected = parse_money(sample)
        except DocumentError:
            expected = None
        assert (None if value is None else Decimal(value)) == expected, sample


def test_the_review_page_is_compact_and_keeps_labels_with_their_values(tmp_path, book, new_page):
    messages = [message("m1"), message("m2", numbers=("FE-9",), errors=["Adjunto ilegible: FE.pdf"])]
    view, pdfs = br.batch_view(messages, FOLDERS, settings(tmp_path, book), None, book)
    panel = started(view=lambda: br.refresh_view(view, messages), pdfs=pdfs)
    try:
        page = new_page(viewport={"width": 390, "height": 844})
        page.goto(panel.url)
        page.get_by_role("heading", name="Facturas por aprobar").wait_for()
        # A locked invoice reads as label/value pairs.
        pairs = page.locator(".readonly > div").evaluate_all(
            "pairs => pairs.map(pair => [pair.querySelector('dt').textContent, pair.querySelector('dd').textContent])")
        assert pairs[:2] == [["Empresa", "Proveedor SAS"], ["Razón social", "Proveedor SAS"]]
        # The amount shows how it will be written, and follows the edits.
        amount = page.get_by_label("Valor").first
        assert page.get_by_text("Se registrará: $ 119.000 COP").count() >= 1
        amount.fill("1.234,5")
        assert page.get_by_text("Se registrará: $ 1.234,5 COP").count() == 1
        # The folder field says which folder is suggested and why.
        assert page.get_by_text("Sugerida: Salud (historial del proveedor).").count() >= 1
        # Only the workbook's name, and no state pill while every message is just pending.
        assert page.locator("#meta").inner_text().startswith(f"Excel: {book.path.name} ·")
        assert page.locator('[data-role="state"]:visible').count() == 0
        # On a phone the approval bar stays small.
        assert page.locator("#bar").bounding_box()["height"] <= 160
    finally:
        panel._closed.set()


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_review_texts_and_controls_are_readable_in_both_themes(tmp_path, book, new_page, theme):
    messages = [message("m1"), message("m2", numbers=("FE-9",), errors=["Adjunto ilegible: FE.pdf"])]
    view, pdfs = br.batch_view(messages, FOLDERS, settings(tmp_path, book), None, book)
    panel = started(view=lambda: br.refresh_view(view, messages), pdfs=pdfs)
    try:
        page = new_page(color_scheme=theme)
        page.goto(panel.url)
        page.get_by_role("heading", name="Facturas por aprobar").wait_for()
        assert_readable(page.locator(".hint:visible, .readonly dt, .meta, .notes li"), theme, at_least=5)
        assert_readable(page.locator(".button:visible"), theme, at_least=3, min_height=38)
    finally:
        panel._closed.set()


# ---------------------------------------------------------------- batch view and approval refusals


def test_extraction_notices_are_shown_in_spanish():
    assert br.readable("El número del asunto no coincide con el del documento: FE-9").startswith(
        "El número del asunto no coincide con el del documento (FE-9)",
    )
    assert br.readable("El correo no trae adjuntos PDF, XML o ZIP.") == "El correo no trae adjuntos PDF, XML o ZIP."
    assert br.readable("factura.zip: supera los 10 MB") == "factura.zip: supera los 10 MB"


def _archive(path, *members):
    from zipfile import ZipFile, ZipInfo

    with ZipFile(path, "w") as archive:
        for name, data, flags in members:
            info = ZipInfo(name)
            info.flag_bits |= flags
            archive.writestr(info, data)


def test_pdf_previews_refuse_everything_that_is_not_one_safe_pdf(tmp_path):
    run = tmp_path / "run"
    run.mkdir()
    _archive(run / "ok.zip", ("Facturas/FE.pdf", b"%PDF uno", 0))
    _archive(run / "solo.zip", ("raro-nombre.pdf", b"%PDF solo", 0))
    _archive(run / "inseguro.zip", ("../FE.pdf", b"%PDF", 0))
    _archive(run / "cifrado.zip", ("FE.pdf", b"%PDF", 0))
    data = bytearray((run / "cifrado.zip").read_bytes())
    for signature, offset in ((b"PK", 6), (b"PK", 8)):  # mark it as encrypted
        data[data.index(signature) + offset] |= 1
    (run / "cifrado.zip").write_bytes(bytes(data))
    (run / "roto.zip").write_bytes(b"no es zip")
    assert br.prepare_pdf_preview(run, "ok.zip:Facturas/FE.pdf").read_bytes() == b"%PDF uno"
    assert br.prepare_pdf_preview(run, "solo.zip:FE.xml").read_bytes() == b"%PDF solo"  # the only document
    for source in (
        "inseguro.zip:FE.xml", "cifrado.zip:FE.pdf", "roto.zip:FE.pdf", "falta.zip:FE.pdf", "../afuera.zip:FE.pdf",
        "ok.zip:../FE.pdf", "ok.zip:Otra/FE.pdf",
    ):
        assert br.prepare_pdf_preview(run, source) is None, source
    (run / "a.pdf").write_bytes(b"%PDF a")
    (run / "b.pdf").write_bytes(b"%PDF b")
    (run / "FE.xml").write_bytes(b"<xml/>")
    assert br.prepare_pdf_preview(run, "FE.xml") is None  # two PDFs, none with its name
    assert br.prepare_pdf_preview(run, "nota.txt") is None
    assert br.prepare_pdf_preview(run, "falta.xml") is None


def test_an_approved_message_shows_what_was_approved(tmp_path, book):
    approved = ReviewedInvoice("Mi empresa", "Proveedor SAS", date(2026, 11, 1), Decimal("5000"), "FE-1", "COP")
    shown = message(numbers=("FE-1",), invoices=[approved], state="approved")
    view, _ = br.batch_view([shown], FOLDERS, settings(tmp_path, book), None, book)
    [invoice] = view["messages"][0]["invoices"]
    assert invoice["company_hint"] == "approved"
    assert invoice["values"]["company"] == "Mi empresa" and invoice["values"]["amount"] == "5000"


def test_an_unreadable_workbook_leaves_company_suggestions_out(tmp_path, book):
    book.path.write_bytes(b"no es un libro")
    view, _ = br.batch_view([message()], FOLDERS, settings(tmp_path, book), None, book)
    assert view["suggestion_error"]


def test_progress_keeps_a_message_that_is_no_longer_in_the_batch(tmp_path, book):
    view, _ = br.batch_view([message("m1")], FOLDERS, settings(tmp_path, book), None, book)
    assert br.refresh_view(view, [])["messages"] == view["messages"]


@pytest.mark.parametrize("raw", [
    [],
    {"approver": 5, "messages": []},
    {"approver": "Santi", "messages": {}},
    {"approver": "Santi", "messages": [], "legacy": []},
    {"approver": "Santi", "messages": ["m1"]},
    {"approver": "Santi", "messages": [{"id": "m1", "folder": "Salud", "invoices": ["FE-1", "FE-2"]}]},
])
def test_a_malformed_approval_saves_nothing(book, journal, raw):
    with pytest.raises(ValueError, match="nválid"):
        br.approve_batch([message()], FOLDERS, journal, book, raw)
    assert journal.load() == []


def test_a_malformed_classification_review_saves_nothing(tmp_path):
    import sqlite3

    store = ClassificationDecisionStore(tmp_path / "decisions.sqlite3")
    context = {"sender": "a@b.example", "subject": "Factura", "supplier": "P", "body": "", "invoices": []}
    report = {"folders": FOLDERS, "messages": [{"classification_context": context}]}
    for raw, error in (
        ([], "Decisiones inválidas"), ({"confirmed": {}}, "Decisiones inválidas"),
        ({"confirmed": [{"id": 0}]}, "Decisiones inválidas"), ({"confirmed": [{"id": "x"}]}, "Decisiones inválidas"),
        ({"confirmed": [{"id": "7"}]}, "Correo desconocido"),
    ):
        with pytest.raises(ValueError, match=error):
            br.save_classification(report, store, raw)

    class Broken:
        def save(self, *args):
            raise sqlite3.OperationalError("database is locked")
    with pytest.raises(ValueError, match="No se guardaron"):
        br.save_classification(report, Broken(), {"approver": "Santi", "confirmed": [{"id": "0", "folder": 3}]})
    assert "confirmed_folder" not in report["messages"][0]


# ---------------------------------------------------------------- panel time limits and refusals


class Ticking(Clock):
    """A clock that moves forward on every reading, so a waiting loop reaches its limit."""

    def __init__(self, step: float) -> None:
        super().__init__()
        self.step = step

    def __call__(self) -> float:
        self.now += self.step
        return self.now


def test_a_panel_nobody_opens_ends_without_approving():
    panel = started(clock=Ticking(700))
    try:
        assert panel.wait_for_decision(poll=0.01) is False
        assert panel.result["message"].startswith("El panel no se abrió a tiempo")
    finally:
        panel.stop()


class CheckedIn(Ticking):
    """A ticking clock whose page checks in at every reading."""

    panel: ReviewPanel | None = None

    def __call__(self) -> float:
        now = super().__call__()
        if self.panel is not None:
            self.panel._last_seen = now
        return now


def test_a_review_that_runs_too_long_ends_without_approving():
    clock = CheckedIn(3600)
    panel = clock.panel = started(clock=clock)
    try:
        assert panel.wait_for_decision(poll=0.01) is False
        assert panel.result["message"].startswith("La revisión superó el tiempo máximo")
    finally:
        panel.stop()


def test_a_finished_panel_stops_when_the_page_no_longer_checks_in():
    clock = Clock()
    panel = started(clock=clock)
    HTTP.get(panel.url + "api/view")
    clock.now += 91
    panel.finish({"summary": "listo"}, poll=0.01)
    with pytest.raises(httpx.HTTPError):
        HTTP.get(panel.url + "api/view", timeout=1)


def test_a_refused_close_action_keeps_the_review_open():
    def refuse(raw):
        raise ValueError("Carpetas invalidas")
    panel = started(actions={"/api/close": refuse})
    try:
        answer = post(panel, "/api/close", {"folders": []})
        assert answer.status_code == 400 and answer.json()["error"] == "Carpetas invalidas"
        assert panel.phase == "review" and not panel._closed.is_set()
    finally:
        panel.stop()


def test_a_pdf_that_disappeared_and_an_unreadable_body_are_answered(tmp_path):
    pdf = tmp_path / "factura.pdf"
    panel = started(pdfs={"abc": pdf}, actions={"/api/approve": lambda raw: {}})
    try:
        missing = HTTP.get(panel.url + "api/pdf/abc")
        assert missing.status_code == 404 and missing.json()["error"] == "El PDF ya no está disponible."
        broken = HTTP.post(panel.url + "api/approve", content=b"{x", headers={
            "Origin": panel.url.rstrip("/"), "X-CSRF-Token": panel._csrf, "Content-Type": "application/json",
        })
        assert broken.status_code == 400
    finally:
        panel.stop()
