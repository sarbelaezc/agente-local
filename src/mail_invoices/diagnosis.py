"""What the invoice feature still lacks before it can read mail, from local files only."""
from __future__ import annotations

from pathlib import Path
from typing import Callable

import yaml

from mail_invoices.gmail_mailbox import gmail_token_path
from mail_invoices.graph_mailbox import token_cache_path
from mail_invoices.settings import GRAPH_CLIENT_ID_MESSAGE, MailSettings, load_settings
from shared.diagnosis import Missing, ollama_has_model

SETTINGS_ANCHOR = "8-facturas-settingsyaml"


def _has_ocr_section(config: Path) -> bool:
    raw = yaml.safe_load(config.read_text(encoding="utf-8"))
    section = raw.get("invoices") if "invoices" in raw else raw
    return bool(section.get("ocr"))


def _session_missing(settings: MailSettings) -> bool:
    path = gmail_token_path() if settings.provider == "gmail" else token_cache_path()
    return not path.is_file()


def first_missing(
    config: Path, ollama: Callable[[str, str], bool | None] = ollama_has_model,
) -> Missing | None:
    """The first missing piece, in the order a person sets them up; None when nothing is.

    It never contacts a mailbox and writes nothing: only files and the local Ollama.
    """
    if not config.is_file():
        return Missing(
            f"{config}",
            "copia config\\settings.example.yaml a esa ruta y complétalo",
            SETTINGS_ANCHOR,
        )
    try:
        settings = load_settings(config)
    except ValueError as exc:
        if str(exc) == GRAPH_CLIENT_ID_MESSAGE:
            return Missing(
                "invoices.graph_client_id en config\\settings.yaml",
                "crea la app de Azure y copia su Application (client) ID",
                "4-app-de-microsoft-outlook",
            )
        return Missing(f"una configuración válida en {config} ({exc})", "corrige config\\settings.yaml", SETTINGS_ANCHOR)
    except (KeyError, TypeError, OSError, yaml.YAMLError) as exc:
        return Missing(
            f"una configuración válida en {config} ({type(exc).__name__}: {exc})",
            "corrige config\\settings.yaml",
            SETTINGS_ANCHOR,
        )
    if settings.provider == "gmail" and not (settings.gmail_client_secrets and settings.gmail_client_secrets.is_file()):
        return Missing(
            f"el archivo de cliente de Google {settings.gmail_client_secrets}",
            "descarga el cliente de Google y guárdalo en esa ruta",
            "5-cliente-de-google-gmail",
        )
    if _session_missing(settings):
        return Missing("la sesión del buzón de facturas", "ejecuta login -Mailbox facturas", SETTINGS_ANCHOR)
    if not settings.workbook.is_file():
        return Missing(
            f"el libro de Excel {settings.workbook}",
            "crea el libro o corrige invoices.workbook en config\\settings.yaml",
            SETTINGS_ANCHOR,
        )
    found = ollama(settings.ollama_url, settings.ollama_model)
    if found is not True:
        return Missing(
            "Ollama activo" if found is None else f"el modelo {settings.ollama_model} en Ollama",
            "inicia Ollama" if found is None else f"ejecuta ollama pull {settings.ollama_model}",
            "2-ollama",
        )
    if _has_ocr_section(config) and not settings.tesseract_executable.is_file():
        return Missing(
            f"Tesseract en {settings.tesseract_executable}",
            "instala Tesseract o corrige invoices.ocr.tesseract_executable",
            "9-ocr-para-pdf-escaneados-opcional",
        )
    return None
