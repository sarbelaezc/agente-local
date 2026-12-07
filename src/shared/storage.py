from __future__ import annotations

import os
import subprocess
from collections.abc import Callable
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


def data_root() -> Path:
    """Folder for local data and configuration of every feature.

    It is ``.local`` inside the project, which Git ignores. Set ``AGENTE_LOCAL_DATA``
    to keep it elsewhere.
    """
    override = os.environ.get("AGENTE_LOCAL_DATA", "").strip()
    return Path(override).expanduser() if override else REPO_ROOT / ".local"


# Folders that Windows OneDrive syncs to Microsoft's cloud; set by the OneDrive client,
# and kept by Windows even while OneDrive is not running.
SYNCED_FOLDER_VARIABLES = ("OneDrive", "OneDriveConsumer", "OneDriveCommercial")
ONEDRIVE_PROCESS = "onedrive.exe"


def onedrive_running() -> bool:
    """Whether the OneDrive client runs now, so it syncs; False when that cannot be told."""
    try:
        listed = subprocess.run(
            ["tasklist", "/FI", f"IMAGENAME eq {ONEDRIVE_PROCESS}", "/NH", "/FO", "CSV"],
            capture_output=True, text=True, errors="replace", timeout=10, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return any(line.strip().lower().startswith(f'"{ONEDRIVE_PROCESS}"') for line in listed.stdout.splitlines())


def synced_folder_warning(folder: Path, running: Callable[[], bool] = onedrive_running) -> str | None:
    """A notice when local data (tokens, the local authority key, databases) sits in a
    OneDrive folder while OneDrive runs; without the client nothing is copied."""
    resolved = folder.expanduser().resolve()
    for variable in SYNCED_FOLDER_VARIABLES:
        synced = os.environ.get(variable, "").strip()
        if synced and resolved.is_relative_to(Path(synced).expanduser().resolve()) and running():
            return (
                f"Aviso: los datos locales ({resolved}) están dentro de OneDrive y se copian a la nube, "
                "incluidas las sesiones de los buzones. Define AGENTE_LOCAL_DATA con una carpeta fuera "
                "de OneDrive (docs/configuracion.md#11-carpeta-de-datos)."
            )
    return None
