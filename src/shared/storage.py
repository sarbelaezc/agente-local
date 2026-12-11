from __future__ import annotations

import ctypes
import os
import subprocess
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from ctypes import wintypes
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


# Accounts that may reach the data folder besides the user: the system and the
# administrators can read any file anyway, and the creator or owner is the user.
OWN_ACCOUNTS = frozenset({"S-1-5-18", "S-1-5-32-544", "S-1-3-0", "S-1-3-4"})
# ACE types that grant access with the SID right after the header and the mask:
# ACCESS_ALLOWED and ACCESS_ALLOWED_CALLBACK. Deny and audit entries take nothing away.
GRANTING_ACES = frozenset({0, 9})
SID_OFFSET = 8
ACCESS_UNKNOWN = "?"


class _AclSize(ctypes.Structure):
    _fields_ = [("AceCount", wintypes.DWORD), ("AclBytesInUse", wintypes.DWORD), ("AclBytesFree", wintypes.DWORD)]


class _AceHeader(ctypes.Structure):
    _fields_ = [("AceType", ctypes.c_ubyte), ("AceFlags", ctypes.c_ubyte), ("AceSize", wintypes.WORD)]


def _windows_api() -> tuple[ctypes.WinDLL, ctypes.WinDLL]:
    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    pointer = ctypes.POINTER(ctypes.c_void_p)
    advapi.GetNamedSecurityInfoW.argtypes = [
        wintypes.LPCWSTR, ctypes.c_int, wintypes.DWORD, ctypes.c_void_p, ctypes.c_void_p, pointer, ctypes.c_void_p, pointer,
    ]
    advapi.GetNamedSecurityInfoW.restype = wintypes.DWORD
    advapi.GetAclInformation.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.c_int]
    advapi.GetAce.argtypes = [ctypes.c_void_p, wintypes.DWORD, pointer]
    advapi.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.LPWSTR)]
    advapi.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    advapi.GetTokenInformation.argtypes = [
        wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
    ]
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    return advapi, kernel


def _check(succeeded: int) -> None:
    if not succeeded:
        raise ctypes.WinError(ctypes.get_last_error())


def _sid_text(advapi: ctypes.WinDLL, kernel: ctypes.WinDLL, sid: int) -> str:
    text = wintypes.LPWSTR()
    _check(advapi.ConvertSidToStringSidW(sid, ctypes.byref(text)))
    try:
        return text.value or ""
    finally:
        kernel.LocalFree(ctypes.cast(text, ctypes.c_void_p))


def _user_sid(advapi: ctypes.WinDLL, kernel: ctypes.WinDLL) -> str:
    token_query, token_user = 8, 1
    token = wintypes.HANDLE()
    _check(advapi.OpenProcessToken(kernel.GetCurrentProcess(), token_query, ctypes.byref(token)))
    try:
        size = wintypes.DWORD()
        advapi.GetTokenInformation(token, token_user, None, 0, ctypes.byref(size))
        buffer = ctypes.create_string_buffer(size.value)
        _check(advapi.GetTokenInformation(token, token_user, buffer, size, ctypes.byref(size)))
        return _sid_text(advapi, kernel, ctypes.c_void_p.from_buffer(buffer).value)
    finally:
        kernel.CloseHandle(token)


@contextmanager
def _folder_acl(advapi: ctypes.WinDLL, kernel: ctypes.WinDLL, folder: Path) -> Iterator[int | None]:
    """The folder's DACL, or None when it has none (which lets everyone in)."""
    file_object, dacl_information = 1, 4
    dacl, descriptor = ctypes.c_void_p(), ctypes.c_void_p()
    error = advapi.GetNamedSecurityInfoW(
        str(folder), file_object, dacl_information, None, None, ctypes.byref(dacl), None, ctypes.byref(descriptor),
    )
    if error:
        raise ctypes.WinError(error)
    try:
        yield dacl.value
    finally:
        kernel.LocalFree(descriptor)


def other_accounts(folder: Path) -> set[str]:
    """SIDs of the accounts other than the user's own that the folder grants access to.

    A folder without an access list returns ACCESS_UNKNOWN: Windows lets everyone in.
    Raises OSError when the access list cannot be read.
    """
    advapi, kernel = _windows_api()
    allowed = OWN_ACCOUNTS | {_user_sid(advapi, kernel)}
    with _folder_acl(advapi, kernel, folder) as dacl:
        if dacl is None:
            return {ACCESS_UNKNOWN}
        size, acl_size_information = _AclSize(), 2
        _check(advapi.GetAclInformation(dacl, ctypes.byref(size), ctypes.sizeof(size), acl_size_information))
        others: set[str] = set()
        for index in range(size.AceCount):
            ace = ctypes.c_void_p()
            _check(advapi.GetAce(dacl, index, ctypes.byref(ace)))
            if _AceHeader.from_address(ace.value).AceType in GRANTING_ACES:
                others.add(_sid_text(advapi, kernel, ace.value + SID_OFFSET))
        return others - allowed


def shared_folder_warning(folder: Path, accounts: Callable[[Path], set[str]] = other_accounts) -> str | None:
    """A notice when other accounts of this computer can reach the local data
    (tokens, statement passwords, the local authority key, databases)."""
    resolved = folder.expanduser().resolve()
    if sys.platform != "win32" or not resolved.is_dir():
        return None
    try:
        others = accounts(resolved)
    except OSError:
        return (
            f"Aviso: no se pudieron leer los permisos de los datos locales ({resolved}); "
            "comprueba que solo tu cuenta tenga acceso (docs/configuracion.md#11-carpeta-de-datos)."
        )
    if not others:
        return None
    return (
        f"Aviso: otras cuentas de este equipo pueden acceder a los datos locales ({resolved}), "
        "incluidas las sesiones de los buzones y las contraseñas de los extractos. Deja la carpeta "
        "solo para tu cuenta (docs/configuracion.md#11-carpeta-de-datos)."
    )
