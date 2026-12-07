from __future__ import annotations

import subprocess
from types import SimpleNamespace

import pytest

from shared import storage
from shared.storage import SYNCED_FOLDER_VARIABLES, onedrive_running, synced_folder_warning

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
