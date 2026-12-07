"""What the monthly close still lacks before it can read mail, from local files only."""
from __future__ import annotations

from pathlib import Path
from typing import Callable

from shared.config import config_path, existing_legacy_files
from shared.diagnosis import MIGRATE_ANCHOR, Missing, ollama_has_model
from monthly_close.domain import configure_owners, parse_owners
from monthly_close.mailboxes import has_graph, load_mailboxes, unverified_mailboxes
from monthly_close.runtime_config import close_settings, has_azure_client_id, open_store, runtime

CLOSE_ANCHOR = "6-cierre-mensual-monthly_close-y-paso-0"


def first_missing(
    data_dir: Path, ollama: Callable[[str, str], bool | None] = ollama_has_model,
    check_ollama: bool = True,
) -> Missing | None:
    """The first missing piece, in the order a person sets them up; None when nothing is.

    It never contacts a mailbox: only files, the local database and the local Ollama
    (not even that with check_ollama False, for a caller that starts Ollama itself).
    """
    path = config_path()
    if not path.is_file():
        if existing_legacy_files():
            return Missing(
                f"{path} (la configuración ahora está en un solo archivo)",
                "ejecuta migrate-config para ver el cambio y repítelo con -Apply",
                MIGRATE_ANCHOR,
            )
        return Missing(
            f"{path}", "copia config\\configuracion.example.yaml a esa ruta y complétalo",
            "1-requisitos-e-instalación",
        )
    raw = close_settings()
    # Mailbox owners are checked against the household, so it is configured first; an
    # invalid owners list stops here with its own message.
    configure_owners(parse_owners(raw.get("owners")).owners)
    boxes = load_mailboxes(raw)
    if has_graph(boxes) and not has_azure_client_id(raw.get("graph_client_id")):
        return Missing(
            "microsoft.client_id en configuracion.yaml",
            "crea la app de Azure y copia su Application (client) ID",
            "4-app-de-microsoft-outlook",
        )
    for box in boxes:
        if box.provider == "gmail" and box.client_secrets and not (data_dir / box.client_secrets).is_file():
            return Missing(
                f"el archivo de cliente de Google {box.client_secrets} (buzón {box.name})",
                f"descarga el cliente de Google y guárdalo como {box.client_secrets} en {data_dir}",
                "5-cliente-de-google-gmail",
            )
    for box in boxes:
        if not (data_dir / box.token_cache).is_file():
            return Missing(
                f"la sesión del buzón {box.name}",
                f"ejecuta login -Mailbox {box.name}",
                CLOSE_ANCHOR,
            )
    settings = runtime()
    store = open_store(data_dir)
    # Saved answers that cannot be read stop with their own error instead of "redo step 0".
    if not store.has_preferences() or not store.preferences().approved_senders:
        return Missing(
            "completar el paso 0 y aprobar los remitentes",
            "abre el panel (serve) y responde el paso 0 con los remitentes exactos",
            CLOSE_ANCHOR,
        )
    unverified = unverified_mailboxes(boxes)
    if unverified:
        return Missing(
            "verificar el recorrido de los buzones " + ", ".join(unverified),
            "ejecuta scan -ReadOnly, revisa el resultado y marca la clave indicada en configuracion.yaml",
            CLOSE_ANCHOR,
        )
    if not check_ollama:
        return None
    found = ollama(settings["ollama_url"], settings["ollama_model"])
    if found is not True:
        return Missing(
            "Ollama activo" if found is None else f"el modelo {settings['ollama_model']} en Ollama",
            "inicia Ollama" if found is None else f"ejecuta ollama pull {settings['ollama_model']}",
            "2-ollama",
        )
    return None
