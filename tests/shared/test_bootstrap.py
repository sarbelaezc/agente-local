from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).parents[2]


def _run_bootstrap(tmp_path: Path, existing: dict[str, bytes] | None = None):
    powershell = shutil.which("powershell.exe")
    if not powershell:
        pytest.skip("Requires Windows PowerShell.")
    root = tmp_path / "project with spaces"
    (root / "scripts").mkdir(parents=True)
    (root / "config").mkdir()
    shutil.copy(REPO / "scripts" / "bootstrap.ps1", root / "scripts")
    for name in ("monthly-close.example.json", "settings.example.yaml"):
        shutil.copy(REPO / "config" / name, root / "config")
    # Unreachable endpoint: the test never touches a real Ollama.
    template = root / "config" / "monthly-close.example.json"
    template.write_text(
        template.read_text(encoding="utf-8").replace("11434", "1"), encoding="utf-8")
    data = tmp_path / "data"
    for relative, content in (existing or {}).items():
        target = (data / relative) if not relative.startswith("config") else root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    env = {**__import__("os").environ, "AGENTE_LOCAL_DATA": str(data)}
    result = subprocess.run(
        [powershell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
         str(root / "scripts" / "bootstrap.ps1"), "-SkipInstall"],
        capture_output=True, text=True, env=env, timeout=120,
    )
    return root, data, result


def test_bootstrap_creates_missing_configuration_from_templates(tmp_path):
    root, data, result = _run_bootstrap(tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    runtime = data / "MonthlyCloseAgent" / "runtime.json"
    settings = root / "config" / "settings.yaml"
    assert runtime.read_bytes() == (root / "config" / "monthly-close.example.json").read_bytes()
    assert settings.read_bytes() == (root / "config" / "settings.example.yaml").read_bytes()
    assert "Creado" in result.stdout
    assert "docs/configuracion.md#3-elegir-buzones" in result.stdout


def test_bootstrap_never_overwrites_existing_configuration(tmp_path):
    existing = {
        "MonthlyCloseAgent/runtime.json": b'{"personal": "kept"}\r\n\xc3\xb1',
        "config/settings.yaml": b"personal: kept\n",
    }
    root, data, result = _run_bootstrap(tmp_path, existing)
    assert result.returncode == 0, result.stdout + result.stderr
    assert (data / "MonthlyCloseAgent" / "runtime.json").read_bytes() == existing[
        "MonthlyCloseAgent/runtime.json"]
    assert (root / "config" / "settings.yaml").read_bytes() == existing["config/settings.yaml"]
    assert "Ya existe" in result.stdout and "no se modifica" in result.stdout


def test_bootstrap_without_ollama_only_warns(tmp_path):
    _, _, result = _run_bootstrap(tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Aviso" in result.stdout and "Ollama" in result.stdout
