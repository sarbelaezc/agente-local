from __future__ import annotations

import argparse
import functools
import hashlib
import json
import logging
import os
import sys
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Iterator
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from shared.lan_access import LanAccess, start_in_background
from shared.diagnosis import ollama_has_model
from shared.local_model import LocalModelError
from shared.config import config_path, load_config, load_secrets, ollama_settings, statements_view
from shared.storage import data_root, shared_folder_warning, synced_folder_warning
from monthly_close.evaluation import (
    RecordingModel, evaluate, format_report, previous_report, save_report, with_panel_categories,
)
from monthly_close.model import OllamaJsonModel
from monthly_close.model_cases import (
    EVENT_FIELDS, SYNTHETIC_DIR, Case, CaseContext, Expected, case_preferences, load_cases, real_dir, results_dir,
    write_case,
)
from monthly_close.rule_suggestions import CategoryHistory, propose_purchase_categories
from monthly_close import credit_ledger
from monthly_close import invesbot
from monthly_close import statements as statements_module
from monthly_close.domain import (
    EMAIL, HOUSEHOLD, OWNERS, PRIMARY_OWNER, UNVERIFIED_NOTE, Preferences, configure_owners, received_local,
)
from monthly_close.extraction import TOO_LONG, EvidenceError, Mail, extract, income_category
from monthly_close.graph_client import GraphClient, interactive_login, silent_token
from monthly_close.diagnosis import first_missing
from monthly_close.runtime_config import load_household, load_merchant_aliases, open_store, runtime
from monthly_close.graph_reader import GraphSourceReader
from monthly_close import gmail_client
from monthly_close.gmail_client import GmailClient
from monthly_close.gmail_reader import GmailSourceReader
from monthly_close.mailboxes import (
    Mailbox, find, load_mailboxes, primary_mailbox, unverified_mailboxes,
)
from shared.pdf_text import PDF_SECONDS, ReadingTime
from shared.run_log import console, detail, report_stop, run_log
from monthly_close.outlook import Candidate, MalformedNotice, OutlookError, StatementFile
from monthly_close.server import create_server
from monthly_close.source_reader import unreadable_id
from monthly_close.store import Store
from monthly_close.store_credits import SETTLED_CREDIT


def default_data_dir() -> Path:
    return data_root() / "MonthlyCloseAgent"


@contextmanager
def open_source(
    data_dir: Path, settings: dict, approved_senders: list[str], mailbox: Mailbox | None = None,
) -> Iterator:
    """Read-only reader of one mailbox (the first member's by default), using its saved session."""
    box = mailbox or primary_mailbox(load_mailboxes(settings))
    if box.provider == "gmail":
        client = GmailClient(gmail_client.silent_token(data_dir / box.token_cache))
        reader = GmailSourceReader(client, approved_senders, box.origin)
    else:
        client = GraphClient(silent_token(
            settings["graph_client_id"], settings.get("graph_authority", "consumers"), data_dir / box.token_cache,
        ))
        # The origin keeps message identifiers stable, so imported notices are not repeated.
        reader = GraphSourceReader(client, approved_senders, box.origin)
    try:
        yield reader
    finally:
        client.close()


def login(data_dir: Path, settings: dict, name: str | None) -> str:
    """Interactive sign-in for one mailbox; the person types the password in the browser."""
    box = find(load_mailboxes(settings), name)
    if box.provider == "gmail":
        assert box.client_secrets is not None
        account = gmail_client.interactive_login(
            data_dir / box.client_secrets, data_dir / box.token_cache, expected=box.address,
        )
        return f"Sesion de Google guardada para {account} (buzon {box.name}). Permiso: solo lectura de Gmail."
    account = interactive_login(
        settings["graph_client_id"], settings.get("graph_authority", "consumers"), data_dir / box.token_cache,
    )
    return f"Sesion de Microsoft guardada para {account}. Permiso: solo lectura de correo."


def months(start: date, end: date) -> list[str]:
    result = []
    current = start.replace(day=1)
    while current < end:
        result.append(current.strftime("%Y-%m"))
        current = (current.replace(day=28) + timedelta(days=4)).replace(day=1)
    return result


# A month closes on this local day of the next month from this hour, so the notices of
# its last day have arrived. Keep in sync with scripts/register-monthly-close.ps1.
CLOSING_DAY = 2
CLOSING_HOUR = 22
# The scheduled close opens Google's sign-in when a member's Gmail session expired and
# waits this long for them before stopping.
RELOGIN_MINUTES = 15


def due_close_month(now: datetime, timezone: str, last_closed: str | None) -> str | None:
    """Most recent month whose close is due (day 2 of the next month from 22:00) and not yet done.

    A run delayed because the computer was off, for example a few days later, closes
    the month that ended; a month already closed is never closed again.
    """
    if now.tzinfo is None:
        raise ValueError("El reloj del cierre necesita zona horaria explicita.")
    local = now.astimezone(ZoneInfo(timezone))
    month_ago = local.replace(day=1) - timedelta(days=1)
    if (local.day, local.hour) < (CLOSING_DAY, CLOSING_HOUR):
        month_ago = month_ago.replace(day=1) - timedelta(days=1)
    month = month_ago.strftime("%Y-%m")
    if last_closed is not None and month <= last_closed:
        return None
    return month


class Progress:
    """One terminal bar for the whole run, never going back.

    Each mailbox gets an equal share; within it, each Outlook folder an equal part, and
    Gmail half for checking its list and half for its notices. Within a part, notice dates
    tell how much of the range was read (a full walk reads newest first, an incremental
    one oldest first). It only draws on an interactive terminal and never prints mail content.
    """

    WIDTH = 24

    def __init__(
        self, start: date, end: date, stream=None, oldest_first: bool = False, mailboxes: int = 1,
    ) -> None:
        self.start, self.end = start, end
        self.oldest_first = oldest_first
        self.stream = sys.stderr if stream is None else stream
        self.enabled = bool(getattr(self.stream, "isatty", lambda: False)())
        self.notices = 0
        self.length = 0
        self.mailboxes = max(mailboxes, 1)
        self.position = 0  # mailboxes finished
        self.name = ""
        self.part = (0.0, 1.0)  # (offset, width) of the current part within the mailbox
        self.done = 0.0

    def mailbox(self, position: int, name: str) -> None:
        """Mailbox number position (0-based) starts."""
        self.position, self.name, self.part = position, name, (0.0, 1.0)

    def update(self, folder: tuple[str, ...] | None, day: date, counted: bool = True) -> None:
        if counted:
            self.notices += 1
        if not self.enabled:
            return
        span = max((self.end - self.start).days, 1)
        read = (day - self.start).days if self.oldest_first else (self.end - day).days
        self._advance(
            min(max(read / span, 0.0), 1.0),
            f"{self._label(folder)} | {max(min(day, self.end), self.start).isoformat()} | {self.notices} avisos",
        )

    def listing(self, label: str, checked: int, total: int) -> None:
        """Progress of the metadata a reader checks before it can visit any notice."""
        self.part = (0.0, 0.5)
        if self.enabled:
            self._advance(checked / max(total, 1), f"{self._label((label,))} | Revisando lista: {checked}/{total} mensajes")
        if checked >= total:
            self.part = (0.5, 0.5)  # the notices come next

    def folder(self, folder: tuple[str, ...] | None, position: int, total: int) -> None:
        """A folder starts: shown even when it brings no notice."""
        self.part = ((position - 1) / max(total, 1), 1 / max(total, 1))
        if self.enabled:
            self._advance(0.0, f"{self._label(folder)} | Carpeta {position}/{total}")

    def _label(self, folder: tuple[str, ...] | None) -> str:
        return (f"{self.name} · " if self.name else "") + " / ".join(folder or ("?",))[:34]

    def _advance(self, fraction: float, detail: str) -> None:
        offset, width = self.part
        self.done = max(self.done, (self.position + offset + width * fraction) / self.mailboxes)
        self._draw(self.done, detail)

    def _draw(self, done: float, detail: str) -> None:
        filled = round(done * self.WIDTH)
        line = f"[{'#' * filled}{'.' * (self.WIDTH - filled)}] {done:4.0%} | {detail}"
        # Pad over the previous bar instead of relying on ANSI support in the console.
        self.stream.write("\r" + line.ljust(self.length))
        self.stream.flush()
        self.length = len(line)

    def clear(self) -> None:
        """Erase the bar so another message can use the line; the next update redraws it."""
        if self.length:
            self.stream.write("\r" + " " * self.length + "\r")
            self.stream.flush()
            self.length = 0


class _ClearProgress(logging.Filter):
    """Let extraction warnings start on a clean line instead of after the bar."""

    def __init__(self, progress: Progress) -> None:
        super().__init__()
        self.progress = progress

    def filter(self, record: logging.LogRecord) -> bool:
        self.progress.clear()
        return True


def check_sessions(data_dir: Path, boxes: list[Mailbox], relogin_minutes: int | None = None) -> None:
    """Check every Gmail session before reading any mailbox, so a run stops before importing.

    With relogin_minutes (scan, import and the scheduled close), an expired session opens Google's
    sign-in in the browser and waits that long for the mailbox owner; the new session
    must belong to the mailbox's configured address. Otherwise the run stops.
    """
    for box in boxes:
        if box.provider != "gmail":
            continue
        try:
            gmail_client.silent_token(data_dir / box.token_cache)()
        except gmail_client.GmailSessionError as exc:
            if relogin_minutes is None:
                raise
            if box.address is None or box.client_secrets is None:
                raise gmail_client.GmailSessionError(
                    f"La sesion de Gmail del buzon {box.name} vencio y no tiene address configurado "
                    "para pedir un nuevo inicio de sesion. Ejecuta login con ese buzon."
                ) from exc
            print(
                f"La sesion de Gmail del buzon {box.name} vencio. Se abre el inicio de sesion de Google "
                f"en el navegador; se espera {relogin_minutes} minutos a que {OWNERS[box.owner]} inicie sesion.",
                flush=True,
            )
            gmail_client.interactive_login(
                data_dir / box.client_secrets, data_dir / box.token_cache,
                timeout_seconds=relogin_minutes * 60, expected=box.address,
            )
            print(f"Sesion de Google renovada (buzon {box.name}).", flush=True)


def scan(
    store: Store, data_dir: Path, settings: dict, preferences: Preferences,
    start: date, end: date, read_only: bool = False, reprocess_empty: bool = False,
    incremental: bool = False, relogin_minutes: int | None = None, capture_cases: bool = False,
) -> None:
    """Read every configured mailbox; incremental reads only what changed since last time.

    An incremental run ignores end: everything new since the saved position is read,
    and start only bounds a mailbox's first synchronisation.
    """
    boxes = load_mailboxes(settings)
    if incremental and (read_only or reprocess_empty):
        raise ValueError("El recorrido incremental no admite solo lectura ni reprocesar avisos.")
    unverified = unverified_mailboxes(boxes)
    if not read_only and unverified:
        raise ValueError(
            "Buzones sin recorrido verificado: " + ", ".join(unverified)
            + ". Ejecuta scan --read-only, revisa el resultado y marca la clave indicada en configuracion.yaml."
        )
    if not preferences.approved_senders:
        raise ValueError("Aprueba primero los remitentes exactos en el panel.")
    if start >= end:
        raise ValueError("El inicio debe ser anterior al fin exclusivo.")
    if not read_only:
        require_model(settings)
    check_sessions(data_dir, boxes, relogin_minutes)
    if not read_only:
        for month in months(start, end):
            store.coverage(
                month, "partial",
                "Recorrido explicito de Bandeja de entrada, Correo no deseado y Elementos "
                "eliminados y Dinero con todas sus subcarpetas; sin conciliar. "
                "Otras carpetas y avisos borrados no estan cubiertos.",
            )
    model = None if read_only else OllamaJsonModel(settings["ollama_url"], settings["ollama_model"])
    mode = ScanMode(read_only, reprocess_empty, incremental, capture_cases)
    progress = Progress(start, end, oldest_first=incremental, mailboxes=len(boxes))
    reports: list[dict] = []
    for position, box in enumerate(boxes):
        if len(boxes) > 1:
            detail(f"Buzon {box.name} ({box.provider}, titular {OWNERS[box.owner]}) desde {start.isoformat()}.")
        progress.mailbox(position, box.name if len(boxes) > 1 else "")
        reports += _scan_mailbox(store, data_dir, settings, box, preferences, start, end, mode, model, progress)
    folders = [report for report in reports if not report.get("retried")]
    print(
        f"Correo: {len(boxes)} {'buzon' if len(boxes) == 1 else 'buzones'}, {len(folders)} carpetas; "
        f"{sum(report['authorized'] for report in folders)} avisos de remitentes autorizados.",
        flush=True,
    )


# Yellow for what needs the person, green for the closing total.
TONES = {"attention": "33", "done": "32"}


def paint(text: str, tone: str) -> str:
    """Color a terminal line; redirected output and NO_COLOR stay plain, and the run log strips it."""
    if os.environ.get("NO_COLOR") or not getattr(sys.stdout, "isatty", lambda: False)() or not _ansi_ready():
        return text
    return f"\x1b[{TONES[tone]}m{text}\x1b[0m"


@functools.cache
def _ansi_ready() -> bool:
    """Whether the console shows color codes; Windows needs them turned on once."""
    if os.name != "nt":  # pragma: no cover - the project runs on Windows
        return True
    import ctypes

    kernel32 = ctypes.windll.kernel32
    handle = kernel32.GetStdHandle(-11)  # standard output
    mode = ctypes.c_ulong()
    if not kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
        return False
    return bool(kernel32.SetConsoleMode(handle, mode.value | 0x0004))  # virtual terminal processing


def attention(text: str) -> None:
    """A line that asks the person to act; it always reaches the terminal."""
    print(paint(f"Atencion: {text}", "attention"), flush=True)


@dataclass(frozen=True)
class ScanMode:
    read_only: bool
    reprocess_empty: bool
    incremental: bool
    capture: bool = False


def _scan_mailbox(
    store: Store, data_dir: Path, settings: dict, box: Mailbox, preferences: Preferences,
    start: date, end: date, mode: ScanMode, model, progress: Progress,
) -> list[dict]:
    """Walk one mailbox; the per-folder lines go to the run log and the reports are returned."""
    scope = hashlib.sha256(json.dumps(
        # merchant_aliases only regroups the panel's ranking, so editing it keeps the resume points.
        [start.isoformat(), end.isoformat(), {k: v for k, v in settings.items() if k != "merchant_aliases"},
         preferences.to_dict()]
        # A reprocessing run keeps its own resume points and never reuses a normal run's.
        + (["reprocess-empty"] if mode.reprocess_empty else [])
        + ([box.name] if box != primary_mailbox(load_mailboxes(settings)) else [])
        + (["incremental"] if mode.incremental else []),
        sort_keys=True, ensure_ascii=False,
    ).encode()).hexdigest()
    failed_ids: set[str] = set()
    unverified_ids: set[str] = set()
    clear_progress = _ClearProgress(progress)
    extraction_log = logging.getLogger("monthly_close.extraction")
    extraction_log.addFilter(clear_progress)
    try:
        reports = _walk(
            store, data_dir, settings, box, box.preferences(preferences), start, end,
            mode, model, scope, failed_ids, unverified_ids, progress,
        )
    finally:
        progress.clear()
        extraction_log.removeFilter(clear_progress)
    _report(store, scope, reports, failed_ids, mode.read_only)
    if unverified_ids:
        attention(
            f"{len(unverified_ids)} aviso(s) de {box.name} importados sin verificar su remitente (DMARC). "
            "Sus movimientos quedan pendientes y marcados en Decision."
        )
    return reports


def flag_unverified(mail: Mail, proposals: list[dict]) -> list[dict]:
    """Proposals of a notice whose sender was not verified: kept, marked and left for a person."""
    if mail.verified:
        return proposals
    return [
        {**event, "decision": None, "note": " · ".join(filter(None, [event.get("note"), UNVERIFIED_NOTE]))}
        for event in proposals
    ]


def _walk(
    store: Store, data_dir: Path, settings: dict, box: Mailbox, preferences: Preferences,
    start: date, end: date, mode: ScanMode, model,
    scope: str, failed_ids: set[str], unverified_ids: set[str], progress: Progress,
) -> list[dict]:
    read_only, reprocess_empty = mode.read_only, mode.reprocess_empty
    received_ids: set[str] = set()
    queued_before = set() if read_only else {row["message_id"] for row in store.queued_failures()}
    ollama_warned = False

    @functools.cache
    def category_history() -> CategoryHistory:
        """What the person decided so far, read once, at the first notice the model reads."""
        return CategoryHistory.from_store(store, preferences.categories)

    @functools.cache
    def owner_ledgers() -> list[dict]:
        """The owner's credit registers, read once, at the first notice the model reads."""
        return [{"suffix": c.suffix, "name": c.name} for c in credit_ledger.load_configs() if c.owner == box.owner]

    with open_source(data_dir, settings, preferences.approved_senders, box) as reader:
        if box.provider == "gmail":
            reader.on_listed = lambda checked, total: progress.listing("Gmail", checked, total)
        else:
            reader.on_folder = lambda position, total: progress.folder(reader.active_folder, position, total)

        def wait(seconds: float) -> None:
            progress.clear()
            print(
                f"{box.provider.capitalize()} pidio esperar o fallo un momento; "
                f"se reintenta en {seconds:.0f} s.", flush=True,
            )

        reader.client.on_wait = wait

        def visit(candidate: Candidate) -> bool | None:
            nonlocal ollama_warned
            if candidate.sender not in preferences.approved_senders:
                raise OutlookError("La carpeta devolvio un remitente no autorizado. Detenido.")
            if read_only:
                return
            checkpoint = reader.checkpoint_key(candidate)
            status = store.scan_status(scope, checkpoint)
            stamp = getattr(reader, "_received", {}).get(candidate.item_id)
            if status == "complete":
                # Resumed runs skip finished notices; show their date when the reader knows it.
                if isinstance(stamp, str):
                    progress.update(
                        getattr(reader, "active_folder", None),
                        received_local(stamp, preferences.timezone).date(),
                    )
                return
            if status == "pending":
                progress.clear()
                print("Reintentando aviso pendiente desde el punto de reanudacion.", flush=True)
            store.scan_checkpoint(scope, checkpoint, "pending")
            unread_id = unreadable_id(box.origin, candidate, stamp) if isinstance(stamp, str) else None
            unreadable = None
            try:
                mail = reader.read(candidate)
            except MalformedNotice as exc:
                if unread_id is None:
                    raise  # without a date it cannot be placed in a month nor found again
                unreadable = exc
                mail = Mail(unread_id, candidate.sender, candidate.subject, stamp, "")
            local_day = received_local(mail.received, preferences.timezone).date()

            def settle() -> None:
                """Forget the entry this notice left in the queue while it could not be read."""
                if unreadable is None and unread_id in queued_before:
                    store.forget_failure(unread_id)

            def queue(field: str, reason: str) -> None:
                folder = " / ".join(reader.active_folder or ())
                store.record_extraction_failure(
                    mail.id, mail.sender, mail.subject, mail.received, local_day.isoformat(), folder, field,
                )
                failed_ids.add(mail.id)
                settle()
                detail(
                    f"Aviso pendiente de revision ({reason}); sin importar movimientos: " + json.dumps({
                        "carpeta": folder, "remitente": mail.sender,
                        "asunto": mail.subject, "fecha": mail.received, "campo": field,
                    }, ensure_ascii=True),
                )

            progress.update(
                getattr(reader, "active_folder", None), local_day, counted=start <= local_day < end,
            )
            if local_day < start:
                if mode.incremental:
                    store.scan_checkpoint(scope, checkpoint, "complete")
                    return None
                return False
            if local_day >= end and not mode.incremental:
                store.scan_checkpoint(scope, checkpoint, "complete")
                return
            if mail.id in failed_ids:
                return
            if any(known in received_ids or (store.seen(known) and not (
                # Notices read before that left no movement, such as income once discarded.
                reprocess_empty and store.processed_without_events(known)
            )) for known in filter(None, (mail.id, mail.claimed_id))):
                settle()
                store.scan_checkpoint(scope, checkpoint, "complete")
                return
            if unreadable is not None:
                queue("unreadable", f"no se puede leer: {unreadable}")
                return
            assert model is not None
            context = CaseContext(
                preferences.to_dict(), store.own_account_suffixes(box.owner), owner_ledgers(),
                card_accounts(store, box.owner, preferences),
                sorted(store.other_member_cards(box.owner)), sorted(store.own_cards(box.owner)),
            )
            recorder = RecordingModel(model) if mode.capture else None
            outcome = Expected("error", None, [])
            local_model_failed = False
            extraction_calls = None
            proposals: list[dict] | None = None
            try:
                proposals = extract(
                    mail, preferences, recorder or model, context.own_accounts, context.known_credits,
                    card_accounts=context.card_accounts,
                    other_cards=frozenset(context.other_cards), own_cards=frozenset(context.own_cards),
                )
                extraction_calls = recorder.calls if recorder else 0
                suggestions, categories_failed = propose_purchase_categories(
                    category_history(), preferences.categories,
                    None if ollama_warned else (recorder or model), proposals,
                )
                if categories_failed and not ollama_warned:
                    ollama_warned = True
                    attention(
                        "Ollama no respondio: las categorias se sugirieron solo con tus reglas y decisiones anteriores."
                    )
                outcome = Expected("events", None, [
                    {**{name: proposal[name] for name in EVENT_FIELDS}, "id": proposal["id"]}
                    for proposal in proposals
                ])
            except EvidenceError as exc:
                outcome = Expected("queued", exc.field, [])
                queue(
                    exc.field,
                    "no cabe en la ventana del modelo" if exc.field == TOO_LONG else "evidencia no literal",
                )
                return
            except ValueError as exc:
                if proposals is not None:
                    raise  # the notice was read; what failed afterwards is not its content
                queue("invalid", f"no pasa la validacion: {exc}")
                return
            except LocalModelError:
                # Ollama failing is not a property of the notice: a case saved now would spoil the reference.
                local_model_failed = True
                raise
            finally:
                # Also runs when extract fails hard, so the failure is kept as a case before it propagates.
                if recorder is not None and not local_model_failed and (
                    recorder.calls if extraction_calls is None else extraction_calls
                ):
                    write_case(real_dir(data_dir), Case(
                        mail.id, "real", False, "", box.owner, mail, context, outcome,
                    ))
            store.import_message(
                mail.id, flag_unverified(mail, proposals), reprocess=reprocess_empty, owner=box.owner,
            )
            if proposals and not mail.verified:
                unverified_ids.add(mail.id)
            if suggestions:
                # Kept so the panel can say where each proposed category came from.
                store.save_category_suggestions(suggestions, replace=False)
            received_ids.add(mail.id)
            settle()
            store.scan_checkpoint(scope, checkpoint, "complete")

        since = datetime.combine(start, datetime.min.time(), ZoneInfo(preferences.timezone))
        if not mode.incremental:
            # Outlook folders are cut by visit (newest first); Gmail also narrows its listing.
            extra = {"since": since} if box.provider == "gmail" else {}
            return reader.walk_folders(settings["max_messages"], visit, **extra)
        saved: set[str] = set()

        def save(folder: str, token: str) -> None:
            store.save_sync(box.name, folder, token)
            saved.add(folder)

        reports = reader.walk_changes(store.sync_state(box.name), since, settings["max_messages"], visit, save)
        store.prune_sync(box.name, saved)
        retried = _retry_queue(store, reader, visit, failed_ids)
        if retried:
            reports.append({"folder": "Cola de revision", "rows": retried, "authorized": retried, "retried": True})
        return reports


# Received header and list timestamps of the same notice differ by seconds; this
# window finds it again without reading a day's worth of alerts.
QUEUE_WINDOW = timedelta(minutes=15)
# Queue entries of statements that could not be read; the rest are notices.
STATEMENT_FIELD = "statement"


def _retry_queue(store: Store, reader, visit, failed_ids: set[str]) -> int:
    """Read again every queued notice of this mailbox: Graph and Gmail no longer report them.

    A notice of another mailbox never matches, because its identity hashes its origin.
    Each one goes through the same visit as a new notice and is imported, queued again
    or skipped exactly as in a full run.
    """
    retried = 0
    for failure in store.queued_failures():
        if failure["field"] == STATEMENT_FIELD:
            continue  # the reconciliation reads every statement again
        if failure["message_id"] in failed_ids or failure["sender"] not in reader.approved_senders:
            continue
        received = datetime.fromisoformat(failure["received"])
        for candidate in reader.locate(failure["sender"], received, QUEUE_WINDOW):
            reader.active_folder = tuple(failure["folder"].split(" / "))
            visit(candidate)
            retried += 1
    return retried


def _report(
    store: Store, scope: str, reports: list[dict], failed_ids: set[str], read_only: bool,
) -> None:
    if not read_only:
        store.clear_scan_progress(scope)
        if failed_ids:
            attention(
                f"{len(failed_ids)} aviso(s) sin extraer. "
                "Revisalos en Decision; cobertura parcial. La siguiente ejecucion los reintenta."
            )
    for report in reports:
        cutoff = (
            "; corte al encontrar un aviso anterior al inicio"
            if report.get("stopped_before_start") else ""
        )
        if report.get("retried"):
            detail(f"Cola de revision: {report['rows']} aviso(s) leidos de nuevo para reintentar su extraccion.")
            continue
        if report.get("incremental"):
            cutoff += "; primera sincronizacion" if report.get("initial") else "; solo cambios desde la anterior"
        detail(
            f"{report['folder']}: {report['rows']} filas verificadas; "
            f"{report['authorized']} de remitentes autorizados{cutoff}."
        )
    if read_only:
        print("Solo metadatos: sin abrir mensajes, Ollama, importaciones ni cambios de decisiones.")


def require_model(settings: dict) -> None:
    """Fail before opening a mailbox if the configured Ollama endpoint lacks the model."""
    found = ollama_has_model(settings["ollama_url"], settings["ollama_model"])
    if found is None:
        raise LocalModelError("Se requiere Ollama activo en el endpoint configurado.")
    if not found:
        raise LocalModelError("El modelo configurado no está instalado en el endpoint de Ollama.")


def card_accounts(store: Store, owner: str, preferences: Preferences) -> dict[str, str]:
    """Last four digits -> configured card account, from the member's own statements.

    Only accounts in the configuration count, and digits seen on two different cards
    are left out, so the notice reading never guesses between them.
    """
    labels: dict[str, set[str]] = {}
    allowed = set(preferences.accounts + preferences.excluded_accounts)
    for product, suffix in store.card_statement_suffixes(owner):
        label = statements_module.PRODUCTS.get(product)
        if label in allowed:
            labels.setdefault(suffix, set()).add(label)
    return {suffix: found.pop() for suffix, found in labels.items() if len(found) == 1}


def run_pilot(store: Store, data_dir: Path, settings: dict, read_only: bool) -> None:
    """Validate or import at most one visible authorized notice, without a broad scan."""
    preferences = store.preferences()
    if not read_only:
        require_model(settings)
    with open_source(data_dir, settings, preferences.approved_senders) as reader:
        mail = reader.read(reader.candidate())
    received_local(mail.received, preferences.timezone)
    if read_only:
        print(
            "Piloto: 1 aviso autorizado validado por origen MIME, Message-ID y fecha con zona. "
            "Sin Ollama ni importacion. El escaneo general sigue bloqueado."
        )
        return
    if store.seen(mail.id) or (mail.claimed_id and store.seen(mail.claimed_id)):
        print("Piloto: aviso ya importado; se conservan las decisiones existentes.")
        return
    model = OllamaJsonModel(settings["ollama_url"], settings["ollama_model"])
    proposals = extract(
        mail, preferences, model, store.own_account_suffixes(PRIMARY_OWNER),
        card_accounts=card_accounts(store, PRIMARY_OWNER, preferences),
    )
    store.import_message(mail.id, flag_unverified(mail, proposals))
    for month in {event["day"][:7] for event in proposals}:
        store.coverage(month, "partial", "Piloto de un solo aviso; no representa el gasto del mes.")
    print(
        f"Piloto: 1 aviso procesado; {len(proposals)} propuestas. "
        "Revisa las decisiones en el panel. El escaneo general sigue bloqueado."
    )


STATEMENT_KEYS = "monthly_close.statement_senders y statement_passwords de secretos.yaml"


def statements_configured() -> bool:
    """Whether the configuration asks for the statements to be read at all."""
    return config_path().is_file() and statements_view(load_config(), load_secrets()) is not None


def statement_settings() -> dict:
    """Statement settings: each owner's PDF password and the exact approved senders.

    The senders are in configuracion.yaml; the passwords, in secretos.yaml, both outside
    Git. Their values are never printed.
    """
    raw = statements_view(load_config(), load_secrets()) or {}
    senders = raw.get("approved_senders")
    passwords = raw.get("passwords", {})
    if not isinstance(passwords, dict) or set(passwords) - set(OWNERS):
        raise ValueError(f"statement_passwords debe tener una contraseña por titular ({', '.join(OWNERS)}).")
    if (
        not passwords or any(not isinstance(item, str) or not item for item in passwords.values())
        or not isinstance(senders, list) or not senders
        or any(not isinstance(item, str) or not EMAIL.fullmatch(item) for item in senders)
    ):
        raise ValueError(f"Los extractos necesitan {STATEMENT_KEYS}: remitentes exactos y una contraseña por titular.")
    return {"passwords": passwords, "approved_senders": [item.lower() for item in senders]}


def reconcile_statements(
    store: Store, data_dir: Path, settings: dict, preferences: Preferences,
    start: date,
) -> dict:
    """Read the statements of every mailbox in memory, reconcile them and import what only they show.

    Each statement belongs to the owner of the mailbox it arrived in. One that cannot be
    read exactly is left out whole and queued for review, which keeps its month
    unreconciled: whoever can send a message must not be able to stop every run.
    """
    config = statement_settings()
    since = datetime.combine(start - timedelta(days=31), datetime.min.time(), ZoneInfo(preferences.timezone))
    found: dict[str, statements_module.Statement] = {}
    read: list[tuple[statements_module.Statement, Mailbox, str, StatementFile]] = []
    unreadable: set[str] = set()
    unverified = 0
    # Anyone can send unverified ones, and many: they share the time of one statement.
    unverified_reading = ReadingTime(PDF_SECONDS)
    for box in load_mailboxes(settings):
        with open_source(data_dir, settings, preferences.approved_senders, box) as reader:
            for sender in config["approved_senders"]:
                for file in reader.statement_files(
                    sender, since, statements_module.STATEMENT_NAME, statements_module.MAX_PDF_BYTES,
                ):
                    try:
                        statement = _read_statement(
                            file, config["passwords"], start, box, store.identity_key(box.owner),
                            None if file.verified else unverified_reading,
                        )
                    except statements_module.StatementError as exc:
                        unreadable.add(_queue_statement(store, box, sender, file, exc, preferences.timezone))
                        continue
                    if statement is not None:
                        read.append((statement, box, sender, file))
    # Whose mailboxes each numbered product's statement came to, apart for verified senders.
    owners: dict[tuple, set[str]] = {}
    for statement, *_ in read:
        owners.setdefault((statement.verified, *_numbered(statement)), set()).add(statement.owner)
    for statement, box, sender, file in read:
        key = _numbered(statement)
        claimed = {statement.owner} | (owners.get((True, *key)) or owners[(False, *key)])
        if statement.suffix and len(claimed) > 1:
            # A shared product would count twice or for the wrong person.
            problem = (
                f"El extracto {statement.product} *{statement.suffix} con corte "
                f"{statement.period_end.isoformat()} llega a los buzones de {' y '.join(sorted(claimed))}"
            )
            if statement.verified:
                raise ValueError(f"{problem}; no se sabe de quien es. Detenido sin importar.")
            # Anyone can send one that fails DMARC: it waits for a person and never stops the run.
            unreadable.add(_queue_statement(
                store, box, sender, file,
                f"{problem}; el de {statement.owner} no tiene el remitente verificado (DMARC).", preferences.timezone,
            ))
            continue
        unverified += not statement.verified
        kept = found.get(statement.identity)
        if kept is None or (statement.verified and not kept.verified):
            found[statement.identity] = statement
    for failure in store.queued_failures():
        if failure["field"] == STATEMENT_FIELD and failure["message_id"] not in unreadable and (
            datetime.fromisoformat(failure["received"]) >= since
        ):
            store.forget_failure(failure["message_id"])  # it can be read now, or its e-mail is gone
    if unverified:
        attention(
            f"{unverified} extracto(s) leidos sin verificar su remitente (DMARC). "
            "Los movimientos que solo estan en ellos quedan pendientes y marcados en Decision; "
            "sus saldos no se guardan ni concilian el mes."
        )
    drop_register_movements(found.values(), credit_ledger.load_configs(), store.register_ends())
    report = statements_module.reconcile(list(found.values()), store.state()["transactions"], start)
    events = [
        statements_module.missing_event(
            candidate, preferences.categories[-1], income_category(candidate.movement.description),
        )
        for candidate in report.missing
    ]
    # A statement whose sender was not verified never decides or changes other movements.
    twins = store.new_twins(
        [(line_id, twin_id) for line, line_id, twin_id in report.twins if line.statement.verified],
    )
    proposals: dict[str, dict] = {}
    if any(event["kind"] == "purchase" for event in events):
        model = OllamaJsonModel(settings["ollama_url"], settings["ollama_model"])
        categories = store.preferences().categories
        proposals, model_failed = propose_purchase_categories(
            CategoryHistory.from_store(store, categories), categories, model, events,
        )
        if model_failed:
            attention("Ollama no respondio: las categorias se sugirieron solo con tus reglas y decisiones anteriores.")
    cards = [
        (row_id, candidate.statement.product, candidate.statement.suffix)
        for candidate, row_id in report.matched
        if candidate.statement.verified and candidate.statement.product in statements_module.CARD_PRODUCTS
    ]
    imported = store.record_statements(report.checks(), events, twins, cards)
    if proposals:
        # Kept so the panel can say where each proposed category came from.
        store.save_category_suggestions(proposals, replace=False)
    proposed = len(proposals)
    reclassified = store.reclassify_statement_movements(_statement_kinds(report, preferences))
    return {
        "statements": len(found), "matched": len(report.matched), "missing": len(report.missing),
        "imported": imported, "balances": sum(s.balance_minor is not None for s in found.values()),
        "duplicates": len(twins),
        "reclassified": reclassified,
        "categories_proposed": proposed,
    }


def _numbered(statement: statements_module.Statement) -> tuple[str, str, date]:
    """The product and cut a statement is of, whoever received it."""
    return statement.product, statement.suffix, statement.period_end


def drop_register_movements(
    found, configs: list[credit_ledger.LedgerConfig], ends: dict[tuple[str, str, str], str],
) -> None:
    """Leave out the instalments a credit's payment register gives; balances still count.

    A configured register is the source of every period. A register removed from the
    configuration (a paid-off credit) still covers the periods up to its last imported
    payment, so those statements never import its instalments twice.
    """
    configured = {(config.owner, config.product, config.suffix) for config in configs}
    for statement in found:
        key = (statement.owner, statement.product, statement.suffix)
        if key in configured or ends.get(key, "") >= statement.period_start.isoformat():
            statement.movements = []


def _queue_statement(
    store: Store, box: Mailbox, sender: str, file: StatementFile, problem: Exception | str, timezone: str,
) -> str:
    """Queue a statement that cannot be read or trusted, in the month its name gives; returns its queue id."""
    queue_id = unreadable_id(box.origin, Candidate("", sender, file.name), file.received)
    if store.seen(queue_id):
        detail(f"Extracto ya descartado en Decision: {problem}")
        return queue_id
    received = received_local(file.received, timezone).date()
    period = statements_module.identify(file.name)[1]
    try:
        day = min(date(int(period[:4]), int(period[4:]), 1), received)
    except ValueError:
        day = received
    store.record_extraction_failure(
        queue_id, sender, file.name, file.received, day.isoformat(), box.name, STATEMENT_FIELD,
    )
    attention(f"{problem} Se omite; su mes queda sin conciliar. Revisalo en Decision.")
    return queue_id


def _read_statement(
    file: StatementFile, passwords: dict[str, str], start: date, box: Mailbox,
    identity_key: str | None = None, reading: ReadingTime | None = None,
) -> statements_module.Statement | None:
    """One statement attachment of a mailbox, or None when it is not a statement to reconcile.

    It opens only with the password of the mailbox's owner: a statement of another
    person in that mailbox is never counted as the owner's. A StatementError speaks of
    this statement alone; a missing password is the configuration's and stops the run,
    unless the sender is not verified: anyone can send one of those.
    """
    found_name = statements_module.identify(file.name)
    if found_name is None:
        return None
    product, period = found_name
    if product not in statements_module.PRODUCTS or period < start.strftime("%Y%m"):
        return None
    if box.owner not in passwords:
        missing = f"Falta la contraseña de los extractos de {box.owner} en statement_passwords de secretos.yaml (buzón {box.name})."
        if not file.verified:
            raise statements_module.StatementError(f"{missing} El remitente del extracto no está verificado (DMARC).")
        raise ValueError(missing)
    if file.content is None:
        raise statements_module.StatementError(f"Extracto {product} {period} del buzon {box.name}: {file.problem}")
    try:
        statement = statements_module.parse(
            product, period,
            statements_module.decrypt_text(
                file.content, passwords[box.owner], layout=product == "CTA_AHORROS", reading=reading,
                isolated=not file.verified,
            ),
        )
    except (ValueError, LookupError) as exc:  # also a date or a row the layout does not have
        reason = exc if isinstance(exc, statements_module.StatementError) else "Formato no reconocido."
        raise statements_module.StatementError(
            f"Extracto {product} {period} del buzon {box.name}: {reason} Se probo solo la de {box.owner}: "
            "si el extracto es de otra persona, no se cuenta como suyo."
        ) from exc
    statement.owner = box.owner
    statement.verified = file.verified
    statement.identity_key = identity_key
    return statement


def _statement_kinds(report, preferences: Preferences) -> dict[str, str]:
    """Kind each statement line would get today, for the movements it imported itself.

    A movement imported from a statement matches its own line on the next run, so it
    is never imported again; this lets an improved reader correct it while pending. A
    statement whose sender is not verified changes no kind: its id leaves the kind out.
    """
    kinds = {}
    for candidate, row_id in report.matched:
        if not candidate.statement.verified:
            continue
        event = statements_module.missing_event(
            candidate, preferences.categories[-1], income_category(candidate.movement.description),
        )
        if event["id"] == row_id:
            kinds[row_id] = event["kind"]
    return kinds


@dataclass(frozen=True)
class CreditImport:
    """What one payment register changed; line is the full report.

    review counts the changes a person must look at: everything but a new payment.
    """
    suffix: str
    changes: int
    line: str
    review: int = 0


def import_credit_ledgers(
    store: Store, data_dir: Path, preferences: Preferences,
    configs: list[credit_ledger.LedgerConfig] | None = None,
) -> list[CreditImport]:
    """Import every configured payment register after checking it against the statements.

    A register whose capital differs from any statement period stops the run without
    importing anything from it.
    """
    lines = []
    configs = credit_ledger.load_configs() if configs is None else configs
    if not configs:
        raise ValueError("No hay registros de crédito en monthly_close.credit_ledgers.")
    for config in configs:
        column = "balance_minor" if config.contrast == "capital" else "paid_minor"
        with store.connect() as db:
            periods = [
                (row["period_end"], row[column]) for row in db.execute(
                    f"""SELECT period_end, {column} FROM statement_checks WHERE owner=? AND product=?
                    AND suffix=? AND {column} IS NOT NULL AND identity NOT LIKE ? ORDER BY period_end""",
                    (config.owner, config.product, config.suffix, SETTLED_CREDIT + "%"),
                )
            ]
        if len(periods) < 2:
            raise ValueError(f"Faltan extractos del crédito *{config.suffix} para contrastar el registro.")
        first = date.fromisoformat(periods[0][0])
        payments = credit_ledger.read_payments(config, first.replace(day=1))
        problems = (
            credit_ledger.contrast(payments, periods) if config.contrast == "capital"
            else credit_ledger.contrast_payments(payments, periods)
        )
        if problems:
            raise ValueError(f"El registro del crédito *{config.suffix} no cuadra con el banco: " + "; ".join(problems))
        balances = periods
        category = config.category if config.category in preferences.categories else preferences.categories[-1]
        result = store.import_credit_ledger(
            config.owner, config.suffix,
            credit_ledger.events(config, payments, category, store.identity_key(config.owner)), config.product,
            first.replace(day=1).isoformat(),
        )
        # Only a balance of capital can be settled by capital: a mortgage's includes interest.
        settled = credit_ledger.settled_on(payments, periods[-1]) if config.contrast == "capital" else None
        store.set_credit_settled(config.owner, config.product, config.suffix, settled)
        review = result["corrected"] + result["replaced"] + result["possible_duplicates"]
        lines.append(CreditImport(
            config.suffix, result["imported"] + review,
            f"Credito *{config.suffix}: {len(payments)} pagos leidos; cuadra con {len(balances) - 1} periodos del banco; "
            f"{result['imported']} nuevos, {result['corrected']} pagos que ya no estan en el registro quitados, "
            f"{result['replaced']} cuotas del extracto reemplazadas, "
            f"{result['possible_duplicates']} posibles duplicados anotados.", review,
        ))
    return lines


@dataclass(frozen=True)
class InvesbotImport:
    """The Invesbot reports read: one line per plan, and the differences a person must review."""
    reports: int
    restored: int
    lines: list[str]
    attention: list[str]


def import_invesbot_reports(store: Store, data_dir: Path) -> InvesbotImport | None:
    """Store the Invesbot report checks and restore the contributions they show; lines carry no amounts.

    Every report is read and validated before anything is stored, and all of them are
    used on every run so an older report added later recalculates the next one.
    """
    reports = invesbot.read_reports(data_dir)
    if not reports:
        return None
    keys = store.identity_keys()
    reports = [replace(r, identity_key=keys[r.owner]) if r.owner in keys else r for r in reports]
    plans_by_owner: dict[str, set[str]] = {}
    for report in reports:
        plans_by_owner.setdefault(report.owner, set()).add(report.plan)
    restored = store.restored_invesbot_ids()
    restore: list[str] = []
    differences: dict[str, tuple[int, int]] = {}
    justified_by: dict[str, str] = {}
    blocked: list[str] = []
    for owner in plans_by_owner:
        movements = store.invesbot_movements(owner)
        if invesbot.has_unattributed(movements, owner, plans_by_owner):
            blocked.append(owner)
        outcome = invesbot.plan_outcome(
            [r for r in reports if r.owner == owner], movements, plans_by_owner, restored)
        restore += outcome.restore
        differences |= outcome.differences
        justified_by |= outcome.justified_by
    store.apply_invesbot(invesbot.period_checks(reports), invesbot.Outcome(restore, differences, justified_by))
    lines, review, restored_now = [], [], 0
    for owner, plan in sorted({(r.owner, r.plan) for r in reports}):
        own = [r for r in reports if (r.owner, r.plan) == (owner, plan)]
        identities = {invesbot.report_identity(r) for r in own}
        again = sum(1 for identity in justified_by.values() if identity in identities)
        restored_now += again
        lines.append(f"Invesbot {plan} ({owner}): {len(own)} informes leídos; {again} aportes contados de nuevo.")
        latest = max(own, key=lambda r: r.period_end)
        expected, recorded = differences.get(invesbot.report_identity(latest), (0, 0))
        if expected != recorded:
            more = "más" if expected > recorded else "menos"
            review.append(
                f"Invesbot {plan}: el informe de {invesbot.MONTH_NAMES[latest.period_end.month]} "
                f"cuenta {more} aportes que los registrados; revisa el panel.")
    review += [
        f"Invesbot ({owner}): hay aportes de Invesbot que no son de ningún plan con informe; "
        "no se corrige ninguno automáticamente." for owner in sorted(blocked)
    ]
    return InvesbotImport(len(reports), restored_now, lines, review)


def refresh_reconciled_coverage(store: Store, preferences: Preferences) -> None:
    """Mark the closed months the statements reconcile, and undo those that stopped qualifying."""
    today = datetime.now(ZoneInfo(preferences.timezone)).date()
    changed = store.update_reconciled_coverage(today)
    if changed["reconciled"]:
        print("Meses conciliados con los extractos: " + ", ".join(changed["reconciled"]) + ".", flush=True)
    if changed["revoked"]:
        attention("meses que dejaron de estar conciliados: " + ", ".join(changed["revoked"]) + ".")


def statements_since(start: date, today: date) -> date:
    """First day of the statements to read: January 1st, of last year during the first quarter.

    The statements of a year's last quarter arrive in the next one, when a normal scan
    already starts on January 1st; without them its last months would never reconcile.
    """
    return date(min(start, today - timedelta(days=90)).year, 1, 1)


def run_complements(store: Store, data_dir: Path, settings: dict, preferences: Preferences, start: date) -> None:
    """After a mailbox scan: reconcile the bank statements, then import the credit registers and the Invesbot reports.

    Each step runs only when its local configuration exists. Statements come first,
    because the registers are checked against their balances and payments. Any
    failure stops the run, like the scan itself.
    """
    if statements_configured():
        since = statements_since(start, datetime.now(ZoneInfo(preferences.timezone)).date())
        result = reconcile_statements(store, data_dir, settings, preferences, since)
        detail(
            f"Extractos: {result['statements']} leidos desde {since.isoformat()}; {result['matched']} coinciden con "
            f"los avisos; {result['imported']} importados como pendientes; "
            f"{result['duplicates']} posibles duplicados por revisar."
        )
        print(f"Extractos: {result['statements']} leidos.", flush=True)
        if result["imported"]:
            attention(f"{result['imported']} movimientos solo estan en los extractos; quedan pendientes en Decision.")
        if result["duplicates"]:
            attention(f"{result['duplicates']} compras del extracto se parecen a otra ya registrada; revisalas en Decision.")
    configs = credit_ledger.load_configs()
    if configs:
        _report_credits(import_credit_ledgers(store, data_dir, preferences, configs))
    reports = import_invesbot_reports(store, data_dir)
    if reports:
        for line in reports.lines:
            detail(line)
        print(f"Invesbot: {reports.reports} informes leidos; {reports.restored} aportes contados de nuevo.", flush=True)
        for line in reports.attention:
            attention(line)
    refresh_reconciled_coverage(store, preferences)


def _report_credits(credits: list[CreditImport]) -> None:
    """One terminal line for the registers without changes; only what needs review asks for attention."""
    for credit in credits:
        if not credit.changes:
            detail(credit.line)
    quiet = [f"*{credit.suffix}" for credit in credits if not credit.changes]
    if quiet:
        joined = quiet[0] if len(quiet) == 1 else ", ".join(quiet[:-1]) + " y " + quiet[-1]
        print(f"{'Credito' if len(quiet) == 1 else 'Creditos'} {joined}: cuadran con el banco; sin cambios.", flush=True)
    for credit in credits:
        if credit.review:
            attention(credit.line)
        elif credit.changes:
            print(credit.line, flush=True)


CASE_SETS = {"synthetic": "sinteticos", "real": "reales", "all": "todos"}


def evaluate_model(data_dir: Path, selection: str) -> None:
    """Score the extraction on the chosen cases and save the report; nothing else is written."""
    configure_owners(load_household())  # what open_store does, without opening the store
    settings = runtime()
    require_model(settings)
    cases: list[Case] = []
    history_store: Store | None = None
    if selection in {"synthetic", "all"}:
        cases += load_cases(SYNTHETIC_DIR)
    if selection in {"real", "all"}:
        real = load_cases(real_dir(data_dir))
        database = data_dir / "close.sqlite3"
        if real and database.is_file():
            ids = [event["id"] for case in real for event in case.expected.events if "id" in event]
            history_store = Store.attach(database)
            categories = history_store.categories_of(ids)
            real = [case if case.confirmed else with_panel_categories(case, categories) for case in real]
        cases += real
    if not cases:
        raise ValueError("No hay casos para evaluar: guarda avisos reales con import -SaveCases.")
    case_set = CASE_SETS[selection]
    model = OllamaJsonModel(settings["ollama_url"], settings["ollama_model"])

    def history_for(case: Case) -> CategoryHistory | None:
        """Real cases use the person's rules and decisions except the case's own notice."""
        if case.origin == "synthetic" or history_store is None:
            return None
        try:
            categories = case_preferences(case).categories
        except ValueError:
            return None  # the case itself scores as an error; there is no category list to build a history from
        return CategoryHistory.from_store(history_store, categories, exclude_message=case.mail.id)

    report = evaluate(cases, model, case_set, settings["ollama_model"], history_for=history_for)
    print(format_report(report, previous_report(results_dir(data_dir), case_set)))
    print(f"Resultado guardado en {save_report(results_dir(data_dir), report, datetime.now())}")


def run(args: argparse.Namespace) -> None:
    data_dir = args.data_dir.expanduser().resolve()
    if args.command == "check-config":
        # Before opening the store: without the configuration the diagnosis says what to do first.
        warnings = [synced_folder_warning(data_dir)]
        warnings += [shared_folder_warning(folder) for folder in dict.fromkeys((data_root().resolve(), data_dir))]
        for warning in filter(None, warnings):
            print(warning, file=sys.stderr)
        missing = first_missing(data_dir, ollama=ollama_has_model, check_ollama=not getattr(args, "skip_ollama", False))
        if missing is not None:
            # stderr: the launcher hides this command's output but shows its errors.
            print(missing.message, file=sys.stderr)
            raise SystemExit(1)
        print("Paso 0, remitentes y configuración presentes; buzones verificados.")
        return
    if args.command == "evaluate-model":
        # Before opening the store: the evaluation only reads and must never migrate or create it.
        evaluate_model(data_dir, args.cases or "all")
        return
    store = open_store(data_dir)
    if getattr(args, "owner", None) not in (None, HOUSEHOLD, *OWNERS):
        raise ValueError("--owner debe ser " + ", ".join([*OWNERS, HOUSEHOLD]) + ".")
    if args.command == "serve":
        try:
            model = OllamaJsonModel(*ollama_settings(load_config()))
        except (ValueError, OSError):
            model = None  # Without a valid ollama section the panel works, minus rule suggestions.
        server = create_server(store, args.port, model, load_merchant_aliases())
        print(f"Panel local: http://127.0.0.1:{server.server_port}", flush=True)
        # The same handler, with its checks, on the private address for paired devices.
        network = LanAccess("cierre", announce=console).serve(
            server.RequestHandlerClass,
        ) if args.lan else None
        if network is not None:
            start_in_background(network)
        try:
            server.serve_forever()
        finally:
            server.server_close()
            if network is not None:
                network.shutdown()
                network.server_close()
        return
    if args.command == "summary":
        month = args.month or datetime.now().strftime("%Y-%m")
        datetime.strptime(month, "%Y-%m")
        print(store.summary(month, args.owner or PRIMARY_OWNER))
        return
    if args.command == "merge-category":
        if not args.source_category or not args.target_category:
            raise ValueError("Usa --from y --to con dos categorias configuradas.")
        result = store.merge_category(args.source_category, args.target_category)
        print(
            f"Categoria «{args.source_category}» unida a «{args.target_category}»: "
            f"{result['movements']} movimientos y {result['rules']} reglas movidos."
        )
        return
    if args.command == "payroll-deduction":
        if not args.owner or not args.suffix:
            raise ValueError("Usa --owner y --suffix con los últimos cuatro dígitos del crédito.")
        changes = store.set_payroll_deduction(args.owner, args.suffix)
        print(f"Credito *{args.suffix} descontado por nomina de {args.owner}. Ingresos de nomina agregados o ajustados: {changes}.")
        return
    if args.command == "owner-account":
        if not args.owner or not args.suffix:
            raise ValueError("Usa --owner y --suffix con los ultimos cuatro digitos.")
        flagged = store.set_owner_account(args.owner, args.suffix)
        print(f"Cuenta *{args.suffix} asignada a {args.owner}. Movimientos marcados entre titulares: {flagged}.")
        return
    preferences = store.preferences()
    now = datetime.now(ZoneInfo(preferences.timezone))
    closing_month = (
        due_close_month(now, preferences.timezone, store.last_close()) if args.command == "scheduled" else None
    )
    if args.command == "scheduled" and closing_month is None:
        print("Sin cierre pendiente: el ultimo mes vencido ya esta cerrado.")
        return
    settings = runtime()
    if args.command == "pilot":
        run_pilot(store, data_dir, settings, args.read_only)
        return
    if args.command == "login":
        print(login(data_dir, settings, getattr(args, "mailbox", None)))
        return
    if args.command == "scheduled":
        assert closing_month is not None
        start = date.fromisoformat(closing_month + "-01")
        end = now.date() + timedelta(days=1)
        print(f"Cierre de {closing_month}.", flush=True)
        # A completed scan is idempotent and human choices survive every run.
        scan(
            store, data_dir, settings, preferences, start, end,
            incremental=True, relogin_minutes=RELOGIN_MINUTES,
        )
        run_complements(store, data_dir, settings, preferences, start)
        summary = store.summary(closing_month)
        (data_dir / "last-close.txt").write_text(summary + "\n", encoding="utf-8")
        store.record_close(closing_month)
        print(summary)
        return
    # Without dates, a normal scan reads only what changed since the last one (delta).
    incremental = not (args.start or args.end or args.read_only or args.reprocess_empty)
    before = store.movement_ids()
    if args.end:
        end = date.fromisoformat(args.end)
    else:
        end = now.date() + timedelta(days=1) if incremental else now.date().replace(day=1)
    # The year of the last day read: in January the closed months are those of last year.
    start = date.fromisoformat(args.start) if args.start else date((end - timedelta(days=1)).year, 1, 1)
    if start >= end:
        raise ValueError("Usa --start y --end (fin exclusivo); el rango debe contener dias.")
    scan(
        store, data_dir, settings, preferences, start, end,
        read_only=args.read_only, reprocess_empty=args.reprocess_empty, incremental=incremental,
        relogin_minutes=RELOGIN_MINUTES, capture_cases=getattr(args, "save_cases", False),
    )
    if not args.read_only:
        run_complements(store, data_dir, settings, preferences, start)
        print(paint(
            f"Importacion terminada: {len(store.movement_ids() - before)} movimientos nuevos; "
            f"{store.undecided_count()} por decidir; {len(store.queued_failures())} avisos sin extraer.",
            "done",
        ))
        if getattr(args, "log_path", None):
            print(f"Detalle en el registro: {args.log_path}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Cierre mensual local: buzon de Outlook por Microsoft Graph + Ollama.")
    parser.add_argument(
        "command",
        choices=[
            "serve", "login", "pilot", "scan", "summary", "scheduled", "check-config",
            "owner-account", "payroll-deduction", "merge-category", "evaluate-model",
        ],
    )
    parser.add_argument("--data-dir", type=Path, default=default_data_dir())
    parser.add_argument(
        "--owner",
        help=f"Con summary, titular (titular1, titular2…) u hogar (por defecto {PRIMARY_OWNER}); con owner-account, titular.",
    )
    parser.add_argument("--suffix", help="Con owner-account, ultimos cuatro digitos de la cuenta.")
    parser.add_argument("--mailbox", help="Con login, nombre del buzón de monthly_close.mailboxes (por defecto el principal: el Outlook del primer titular o, sin él, su primer buzón).")
    parser.add_argument(
        "--log-file", type=Path,
        help="Registro de esta ejecucion dentro de la carpeta logs de los datos (el lanzador lo indica).",
    )
    parser.add_argument("--from", dest="source_category", help="Con merge-category, categoria que desaparece.")
    parser.add_argument("--to", dest="target_category", help="Con merge-category, categoria que la recibe.")
    parser.add_argument("--port", type=int, default=8766)
    parser.add_argument(
        "--lan", action="store_true",
        help="Con serve, abre tambien el panel a dispositivos emparejados de la red de casa (HTTPS).",
    )
    parser.add_argument(
        "--skip-ollama", action="store_true",
        help="Con check-config, no comprueba Ollama (el lanzador lo inicia y comprueba despues).",
    )
    parser.add_argument("--start", help="YYYY-MM-DD")
    parser.add_argument("--end", help="YYYY-MM-DD, exclusivo")
    parser.add_argument("--month", help="YYYY-MM")
    parser.add_argument(
        "--read-only", action="store_true",
        help="Con pilot valida un aviso; con scan recorre las carpetas autorizadas solo con metadatos.",
    )
    parser.add_argument(
        "--reprocess-empty", action="store_true",
        help="Con scan, vuelve a leer los avisos ya procesados que no dejaron movimientos.",
    )
    parser.add_argument(
        "--save-cases", action="store_true",
        help="Con scan, guarda en los datos locales los avisos que lee el modelo para evaluarlo despues.",
    )
    parser.add_argument(
        "--cases", choices=sorted(CASE_SETS),
        help="Con evaluate-model, los casos a evaluar: synthetic, real o all (por defecto).",
    )
    args = parser.parse_args()
    if args.cases and args.command != "evaluate-model":
        parser.error("--cases solo se permite con evaluate-model.")
    if args.save_cases and (args.command != "scan" or args.read_only):
        parser.error("--save-cases solo se permite con scan, sin --read-only.")
    if args.reprocess_empty and (args.command != "scan" or args.read_only):
        parser.error("--reprocess-empty solo se permite con scan, sin --read-only.")
    if args.mailbox and args.command != "login":
        parser.error("--mailbox solo se permite con login.")
    if args.read_only and args.command not in {"pilot", "scan"}:
        parser.error("--read-only solo se permite con pilot o scan.")
    if args.skip_ollama and args.command != "check-config":
        parser.error("--skip-ollama solo se permite con check-config.")
    if args.lan and args.command != "serve":
        parser.error("--lan solo se permite con serve.")
    data_dir = args.data_dir.expanduser().resolve()
    try:
        with run_log(data_dir, args.command, args.log_file) as log_path:
            args.log_path = log_path
            _run_reporting(args)
    except ValueError as exc:  # an invalid --log-file, before anything ran
        print(f"Detenido: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


def _run_reporting(args: argparse.Namespace) -> None:
    """Run a command and report failures without message bodies; the run log keeps them."""
    try:
        run(args)
    except KeyboardInterrupt:
        print("Detenido por el usuario.", file=sys.stderr)
        raise SystemExit(130)
    except (
        ValueError, OSError, KeyError, ZoneInfoNotFoundError,
        OutlookError, LocalModelError,
    ) as exc:
        # No message bodies or model payloads in terminal/task diagnostics.
        report_stop(exc, {"monthly_close", "shared"})
        raise SystemExit(1) from exc


if __name__ == "__main__":
    main()
