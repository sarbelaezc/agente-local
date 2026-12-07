from __future__ import annotations

import os
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


def data_root() -> Path:
    """Folder for local data and configuration of every feature.

    It is ``.local`` inside the project, which Git ignores. Set ``AGENTE_LOCAL_DATA``
    to keep it elsewhere.
    """
    override = os.environ.get("AGENTE_LOCAL_DATA", "").strip()
    return Path(override).expanduser() if override else REPO_ROOT / ".local"


# Folders that Windows OneDrive syncs to Microsoft's cloud; set by the OneDrive client.
SYNCED_FOLDER_VARIABLES = ("OneDrive", "OneDriveConsumer", "OneDriveCommercial")


def synced_folder_warning(folder: Path) -> str | None:
    """A notice when local data (tokens, the local authority key, databases) sits in OneDrive."""
    resolved = folder.expanduser().resolve()
    for variable in SYNCED_FOLDER_VARIABLES:
        synced = os.environ.get(variable, "").strip()
        if synced and resolved.is_relative_to(Path(synced).expanduser().resolve()):
            return (
                f"Aviso: los datos locales ({resolved}) están dentro de OneDrive y se copian a la nube, "
                "incluidas las sesiones de los buzones. Define AGENTE_LOCAL_DATA con una carpeta fuera "
                "de OneDrive (docs/configuracion.md#11-carpeta-de-datos)."
            )
    return None
