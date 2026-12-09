from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path

from mail_invoices import workflow
from mail_invoices.mailbox import MailboxError
from mail_invoices.settings import load_settings
from shared.config import config_path
from shared.local_model import LocalModelError
from shared.run_log import report_stop, run_log
from shared.storage import data_root, synced_folder_warning

def invoice_data_dir() -> Path:
    return data_root() / "MailInvoiceAgent"


def _command_name(args: argparse.Namespace) -> str:
    if args.process_invoice_batch:
        return "batch"
    if args.resume_invoice_batch:
        return "resume"
    if args.login:
        return "login"
    if args.cleanup_batches:
        return "cleanup"
    if args.capture_cases:
        return "capture-cases"
    if args.evaluate_model:
        return "evaluate-model"
    return "check-config"


def main() -> int:
    parser = argparse.ArgumentParser(description="Organizador de facturas de Hotmail con revision humana.")
    parser.add_argument(
        "--config", type=Path,
        help="Configuracion (por defecto configuracion.yaml en la carpeta de datos local).",
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--process-invoice-batch", action="store_true", help="Prepara un lote y abre el panel para revisarlo y aprobarlo.",
    )
    mode.add_argument(
        "--resume-invoice-batch", action="store_true", help="Retoma los lotes pendientes sin volver a leer el buzon.",
    )
    mode.add_argument("--login", action="store_true", help="Inicia sesion en el buzon de facturas (Microsoft Graph o Gmail, segun invoices.provider).")
    mode.add_argument(
        "--check-config", action="store_true",
        help="Dice qué falta para usar las facturas, sin contactar el buzón ni escribir nada.",
    )
    mode.add_argument(
        "--cleanup-batches", action="store_true",
        help="Muestra (o con --apply borra) los registros de lotes archivados, excluidos o de otra configuracion.",
    )
    mode.add_argument(
        "--capture-cases", action="store_true",
        help="Guarda casos de evaluacion de los correos ya archivados y del Excel, solo leyendo.",
    )
    mode.add_argument(
        "--evaluate-model", action="store_true",
        help="Mide los prompts de facturas con los casos guardados, sin abrir el buzon.",
    )
    parser.add_argument(
        "--cases", choices=("synthetic", "real", "all"),
        help="Con --evaluate-model, que casos medir (por defecto all).",
    )
    parser.add_argument(
        "--older-than-days", type=int,
        help="Con --cleanup-batches, borra los archivados de hace mas de estos dias (0-3650, por defecto 30).",
    )
    parser.add_argument(
        "--apply", action="store_true",
        help="Con --cleanup-batches, copia la base y borra; sin esta opcion solo muestra la vista previa.",
    )
    parser.add_argument(
        "--batch-size", type=int, default=10, help="Correos por lote (1-20, por defecto 10).",
    )
    parser.add_argument(
        "--days", type=int, default=90,
        help="Dias hacia atras que se buscan en la bandeja (1-365, por defecto 90).",
    )
    parser.add_argument(
        "--lan", action="store_true",
        help="Con un lote, abre tambien el panel a los dispositivos emparejados de la red de casa (HTTPS).",
    )
    parser.add_argument(
        "--log-file", type=Path,
        help="Registro de esta ejecucion dentro de la carpeta logs de los datos (el lanzador lo indica).",
    )
    args = parser.parse_args()
    args.config = args.config or config_path()
    if not 1 <= args.days <= 365:
        parser.error("--days debe estar entre 1 y 365")
    if not 1 <= args.batch_size <= 20:
        parser.error("--batch-size debe estar entre 1 y 20")
    if args.lan and not (args.process_invoice_batch or args.resume_invoice_batch):
        parser.error("--lan solo aplica a --process-invoice-batch y --resume-invoice-batch")
    if (args.apply or args.older_than_days is not None) and not args.cleanup_batches:
        parser.error("--apply y --older-than-days requieren --cleanup-batches")
    if args.cases and not args.evaluate_model:
        parser.error("--cases requiere --evaluate-model")
    if args.older_than_days is None:
        args.older_than_days = 30
    if not 0 <= args.older_than_days <= 3650:
        parser.error("--older-than-days debe estar entre 0 y 3650")
    command = _command_name(args)
    try:
        with run_log(invoice_data_dir(), command, args.log_file, feature="facturas"):
            return _run_reporting(args)
    except ValueError as exc:  # an invalid --log-file, before anything ran
        print(f"Detenido: {exc}", file=sys.stderr)
        return 1


def _run_reporting(args: argparse.Namespace) -> int:
    """Run a command and report failures without message bodies; the run log keeps them."""
    try:
        code = _run(args)
    except KeyboardInterrupt:
        print("Detenido por el usuario.", file=sys.stderr)
        return 130
    except (ValueError, OSError, LookupError, sqlite3.Error, MailboxError, LocalModelError) as exc:
        report_stop(exc, {"mail_invoices", "shared"})
        return 1
    print(f"Resultado: {'sin errores' if code == 0 else f'con pendientes o errores (codigo {code})'}.", file=sys.stderr)
    return code


def _run(args: argparse.Namespace) -> int:
    if args.check_config:
        # Before load_settings: an incomplete configuration is the answer, not an error.
        from mail_invoices.diagnosis import first_missing

        warning = synced_folder_warning(data_root())
        if warning:
            print(warning, file=sys.stderr)
        missing = first_missing(args.config)
        if missing is not None:
            print(missing.message, file=sys.stderr)
            return 1
        print("La configuración de facturas está completa.")
        return 0
    settings = load_settings(args.config)
    if args.process_invoice_batch or args.resume_invoice_batch:
        from mail_invoices.batch_workflow import process_invoice_batch

        return process_invoice_batch(
            settings, args.days, args.batch_size, resume=args.resume_invoice_batch,
            lan=args.lan,
        )
    if args.login:
        return workflow.login(settings)
    if args.capture_cases:
        return capture(settings)
    if args.evaluate_model:
        return evaluate_model(settings, args.cases or "all")
    from mail_invoices.batch_cleanup import cleanup_batches

    return cleanup_batches(settings, args.older_than_days, args.apply)


CASE_SETS = {"synthetic": "sinteticos", "real": "reales", "all": "todos"}


def capture(settings) -> int:
    """Read the filed messages and the workbook into evaluation cases; prints counts only."""
    from datetime import date

    from mail_invoices.case_capture import DAYS, PER_FOLDER, capture_cases
    from mail_invoices.mailbox import open_mailbox
    from mail_invoices.model_cases import real_dir

    with open_mailbox(settings) as mailbox:
        summary = capture_cases(settings, mailbox, invoice_data_dir(), date.today(), workflow._build_ocr(settings))
    print(
        f"Casos guardados en {real_dir(invoice_data_dir())}: {summary.folder_cases} de carpeta y "
        f"{summary.field_cases} de campos ({summary.existing} ya existían). Leídos {summary.messages} correos "
        f"de {summary.folders} carpetas (hasta {PER_FOLDER} por carpeta, últimos {DAYS} días); "
        f"{summary.unmatched} PDF sin una fila única en el Excel."
    )
    return 0


def evaluate_model(settings, selection: str) -> int:
    """Score the invoice prompts; reads cases and confirmed decisions, never the mailbox or Excel."""
    from datetime import datetime

    from mail_invoices.classification_decisions import ClassificationDecisionStore, decisions_path
    from mail_invoices.evaluation import evaluate, format_report, previous_report, save_report
    from mail_invoices.model_cases import SYNTHETIC_DIR, load_cases, real_dir, results_dir
    from shared.local_model import OllamaJsonModel

    cases = []
    if selection in {"synthetic", "all"}:
        cases += load_cases(SYNTHETIC_DIR)
    if selection in {"real", "all"}:
        cases += load_cases(real_dir(invoice_data_dir()))
    if not cases:
        raise ValueError("No hay casos para evaluar: guarda casos reales con invoices-capture-cases.")
    decisions = ClassificationDecisionStore(decisions_path()).load()
    model = OllamaJsonModel(settings.ollama_url, settings.ollama_model)
    report = evaluate(cases, model, CASE_SETS[selection], settings.ollama_model, decisions)
    directory = results_dir(invoice_data_dir())
    previous = previous_report(directory, report.case_set)
    print(format_report(report, previous))
    print(f"Resultado guardado en {save_report(directory, report, datetime.now())}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
