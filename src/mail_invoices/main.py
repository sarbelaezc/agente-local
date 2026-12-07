from __future__ import annotations

import argparse
import sqlite3
import sys
import traceback
from pathlib import Path

from mail_invoices import workflow
from mail_invoices.graph_mailbox import MailboxError
from mail_invoices.settings import load_settings
from shared.local_model import LocalModelError
from shared.run_log import run_log
from shared.storage import data_root

# Read-only diagnostics print invoice fields, senders or subjects: their log keeps
# only progress, stops and the result, never that report.
REPORT_ONLY_ON_SCREEN = {"classify", "scan-inbox", "analyze-file"}


def invoice_data_dir() -> Path:
    return data_root() / "MailInvoiceAgent"


def _command_name(args: argparse.Namespace) -> str:
    if args.process_invoice_batch:
        return "batch"
    if args.resume_invoice_batch:
        return "resume"
    if args.login:
        return "login"
    if args.classify_invoices:
        return "classify"
    if args.scan_inbox:
        return "scan-inbox"
    if args.cleanup_batches:
        return "cleanup"
    if args.check_config:
        return "check-config"
    return "analyze-file"


def main() -> int:
    parser = argparse.ArgumentParser(description="Organizador de facturas de Hotmail con revision humana.")
    parser.add_argument(
        "--config", type=Path, default=Path("config") / "settings.yaml",
        help="Configuracion de facturas (por defecto config\\settings.yaml).",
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
        "--classify-invoices", action="store_true",
        help="Simula la carpeta de cada candidato y la compara con el Excel; nunca mueve correos.",
    )
    mode.add_argument(
        "--analyze-file", type=Path, metavar="RUTA",
        help="Extrae los datos de un XML, PDF o ZIP del equipo (solo lectura).",
    )
    mode.add_argument(
        "--scan-inbox", action="store_true",
        help="Lista los candidatos de la bandeja de entrada (solo lectura, no abre ningun correo).",
    )
    mode.add_argument(
        "--check-config", action="store_true",
        help="Dice qué falta para usar las facturas, sin contactar el buzón ni escribir nada.",
    )
    mode.add_argument(
        "--cleanup-batches", action="store_true",
        help="Muestra (o con --apply borra) los registros de lotes archivados, excluidos o de otra configuracion.",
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
        "--history-folder", action="append", default=[],
        help="Con --classify-invoices, autoriza leer el historial de esta carpeta exacta (solo metadatos).",
    )
    parser.add_argument(
        "--candidate-text",
        help="Con --classify-invoices, solo los candidatos cuya vista previa contiene este texto.",
    )
    parser.add_argument(
        "--days", type=int, default=90,
        help="Dias hacia atras que se buscan en la bandeja (1-365, por defecto 90).",
    )
    parser.add_argument(
        "--no-model", action="store_true", help="No usa Ollama para completar campos.",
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
    if not 1 <= args.days <= 365:
        parser.error("--days debe estar entre 1 y 365")
    if not 1 <= args.batch_size <= 20:
        parser.error("--batch-size debe estar entre 1 y 20")
    if args.lan and not (args.process_invoice_batch or args.resume_invoice_batch):
        parser.error("--lan solo aplica a --process-invoice-batch y --resume-invoice-batch")
    if args.history_folder and not args.classify_invoices:
        parser.error("--history-folder requiere --classify-invoices")
    if args.candidate_text is not None and not args.classify_invoices:
        parser.error("--candidate-text requiere --classify-invoices")
    if (args.apply or args.older_than_days is not None) and not args.cleanup_batches:
        parser.error("--apply y --older-than-days requieren --cleanup-batches")
    if args.older_than_days is None:
        args.older_than_days = 30
    if not 0 <= args.older_than_days <= 3650:
        parser.error("--older-than-days debe estar entre 0 y 3650")
    command = _command_name(args)
    try:
        with run_log(
            invoice_data_dir(), command, args.log_file,
            feature="facturas", capture_output=command not in REPORT_ONLY_ON_SCREEN,
        ):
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
        print(f"Detenido: {exc}", file=sys.stderr)
        frames = [
            frame for frame in traceback.extract_tb(exc.__traceback__)
            if Path(frame.filename).parent.name in {"mail_invoices", "shared"}
        ]
        for frame in frames[-2:]:
            print(f"Punto de parada: {Path(frame.filename).name}:{frame.lineno}.", file=sys.stderr)
        return 1
    print(f"Resultado: {'sin errores' if code == 0 else f'con pendientes o errores (codigo {code})'}.", file=sys.stderr)
    return code


def _run(args: argparse.Namespace) -> int:
    if args.check_config:
        # Before load_settings: an incomplete configuration is the answer, not an error.
        from mail_invoices.diagnosis import first_missing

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
            settings, args.days, not args.no_model, args.batch_size, resume=args.resume_invoice_batch,
            lan=args.lan,
        )
    if args.classify_invoices:
        return workflow.classify_invoices(
            settings, args.days, args.history_folder, not args.no_model, args.candidate_text,
        )
    if args.login:
        return workflow.login(settings)
    if args.scan_inbox:
        return workflow.scan_inbox(settings, args.days)
    if args.cleanup_batches:
        from mail_invoices.batch_cleanup import cleanup_batches

        return cleanup_batches(settings, args.older_than_days, args.apply)
    return workflow.analyze_file(settings, args.analyze_file, not args.no_model)


if __name__ == "__main__":
    raise SystemExit(main())
