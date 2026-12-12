from __future__ import annotations

import subprocess
import sys
from types import SimpleNamespace

import pytest

from shared import storage
from shared.storage import (
    ACCESS_UNKNOWN, SYNCED_FOLDER_VARIABLES, onedrive_running, other_accounts, shared_folder_warning,
    synced_folder_warning,
)

RUNNING = lambda: True  # noqa: E731
STOPPED = lambda: False  # noqa: E731


@pytest.fixture
def no_onedrive(monkeypatch):
    for variable in SYNCED_FOLDER_VARIABLES:
        monkeypatch.delenv(variable, raising=False)


@pytest.mark.parametrize("variable", SYNCED_FOLDER_VARIABLES)
def test_data_inside_onedrive_is_reported_while_onedrive_runs(no_onedrive, monkeypatch, tmp_path, variable):
    monkeypatch.setenv(variable, str(tmp_path / "OneDrive"))
    warning = synced_folder_warning(tmp_path / "OneDrive" / "Proyectos" / ".local", RUNNING)
    assert warning and "dentro de OneDrive" in warning and "AGENTE_LOCAL_DATA" in warning


def test_data_inside_onedrive_is_not_reported_while_onedrive_is_not_running(no_onedrive, monkeypatch, tmp_path):
    monkeypatch.setenv("OneDrive", str(tmp_path / "OneDrive"))
    assert synced_folder_warning(tmp_path / "OneDrive" / ".local", STOPPED) is None


def test_data_outside_onedrive_is_not_reported_and_the_process_is_not_asked(no_onedrive, monkeypatch, tmp_path):
    def never():
        raise AssertionError("no hace falta mirar los procesos")

    assert synced_folder_warning(tmp_path / "datos", never) is None
    monkeypatch.setenv("OneDrive", str(tmp_path / "OneDrive"))
    assert synced_folder_warning(tmp_path / "OneDriveOtro" / "datos", never) is None


@pytest.mark.parametrize("output,running", [
    ('"OneDrive.exe","4321","Console","1","50.000 K"\n', True),
    ("INFO: No tasks are running which match the specified criteria.\n", False),
    ("INFORMACIÓN: no hay tareas ejecutándose que coincidan con los criterios.\n", False),
    ('"OneDriveSetup.exe","1","Console","1","1 K"\n', False),
])
def test_onedrive_running_reads_the_task_list(monkeypatch, output, running):
    calls = []
    monkeypatch.setattr(storage.subprocess, "run", lambda args, **options: calls.append(args) or SimpleNamespace(stdout=output))
    assert onedrive_running() is running
    assert calls[0][:3] == ["tasklist", "/FI", "IMAGENAME eq onedrive.exe"]


@pytest.mark.parametrize("error", [FileNotFoundError("tasklist"), subprocess.TimeoutExpired("tasklist", 10)])
def test_onedrive_running_is_false_when_the_task_list_cannot_be_read(monkeypatch, error):
    def fail(*args, **kwargs):
        raise error

    monkeypatch.setattr(storage.subprocess, "run", fail)
    assert onedrive_running() is False


USERS, GUESTS = "S-1-5-32-545", "S-1-5-32-546"
windows_only = pytest.mark.skipif(sys.platform != "win32", reason="permisos de Windows")


def _grant(folder, *rules):
    subprocess.run(["icacls", str(folder), *rules], check=True, capture_output=True)


@windows_only
def test_a_folder_only_for_the_user_is_not_reported(tmp_path):
    assert other_accounts(tmp_path) == set()
    assert shared_folder_warning(tmp_path) is None


@windows_only
def test_a_folder_other_accounts_can_read_is_reported(tmp_path):
    _grant(tmp_path, "/grant", f"*{USERS}:(OI)(CI)R")
    assert other_accounts(tmp_path) == {USERS}
    warning = shared_folder_warning(tmp_path)
    assert warning and "otras cuentas" in warning and str(tmp_path.resolve()) in warning


@windows_only
def test_a_rule_that_denies_access_is_not_reported(tmp_path):
    _grant(tmp_path, "/deny", f"*{GUESTS}:(OI)(CI)R")
    assert other_accounts(tmp_path) == set()


@windows_only
def test_a_folder_without_an_access_list_lets_everyone_in(tmp_path, monkeypatch):
    @storage.contextmanager
    def no_list(advapi, kernel, folder):
        yield None

    monkeypatch.setattr(storage, "_folder_acl", no_list)
    assert other_accounts(tmp_path) == {ACCESS_UNKNOWN}


@windows_only
def test_permissions_of_a_folder_windows_cannot_open_raise(tmp_path):
    with pytest.raises(OSError):
        other_accounts(tmp_path / "no-existe")


@windows_only
def test_permissions_that_cannot_be_read_are_reported(tmp_path):
    def unreadable(folder):
        raise PermissionError("acceso denegado")

    warning = shared_folder_warning(tmp_path, unreadable)
    assert warning and "no se pudieron leer los permisos" in warning


def test_a_missing_folder_is_not_checked(tmp_path):
    def never(folder):
        raise AssertionError("no hay carpeta que revisar")

    assert shared_folder_warning(tmp_path / "todavia-no", never) is None
