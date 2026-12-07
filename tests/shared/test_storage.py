from __future__ import annotations

import pytest

from shared.storage import SYNCED_FOLDER_VARIABLES, synced_folder_warning


@pytest.fixture
def no_onedrive(monkeypatch):
    for variable in SYNCED_FOLDER_VARIABLES:
        monkeypatch.delenv(variable, raising=False)


@pytest.mark.parametrize("variable", SYNCED_FOLDER_VARIABLES)
def test_data_inside_onedrive_is_reported(no_onedrive, monkeypatch, tmp_path, variable):
    monkeypatch.setenv(variable, str(tmp_path / "OneDrive"))
    warning = synced_folder_warning(tmp_path / "OneDrive" / "Proyectos" / ".local")
    assert warning and "dentro de OneDrive" in warning and "AGENTE_LOCAL_DATA" in warning


def test_data_outside_onedrive_or_without_onedrive_is_not_reported(no_onedrive, monkeypatch, tmp_path):
    assert synced_folder_warning(tmp_path / "datos") is None
    monkeypatch.setenv("OneDrive", str(tmp_path / "OneDrive"))
    assert synced_folder_warning(tmp_path / "OneDriveOtro" / "datos") is None
