from __future__ import annotations

import os
import re
import shutil
import subprocess
import tomllib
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
    for name in ("configuracion.example.yaml", "secretos.example.yaml"):
        shutil.copy(REPO / "config" / name, root / "config")
    # Unreachable endpoint: the test never touches a real Ollama.
    template = root / "config" / "configuracion.example.yaml"
    template.write_text(
        template.read_text(encoding="utf-8").replace("11434", "1"), encoding="utf-8")
    data = tmp_path / "data"
    for relative, content in (existing or {}).items():
        target = (data / relative) if not relative.startswith("config/") else root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    env = {**os.environ, "AGENTE_LOCAL_DATA": str(data)}
    result = subprocess.run(
        [powershell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
         str(root / "scripts" / "bootstrap.ps1"), "-SkipInstall"],
        capture_output=True, text=True, env=env, timeout=120,
    )
    return root, data, result


def test_bootstrap_creates_missing_configuration_from_the_template(tmp_path):
    root, data, result = _run_bootstrap(tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    config = data / "configuracion.yaml"
    assert config.read_bytes() == (root / "config" / "configuracion.example.yaml").read_bytes()
    # The secrets file is only for statements: never created with a placeholder password.
    assert not (data / "secretos.yaml").exists()
    assert "Creado" in result.stdout
    assert "Aviso: Ollama no responde en http://127.0.0.1:1." in result.stdout or "falta Ollama" in result.stdout
    assert "docs/configuracion.md#3-elegir-buzones" in result.stdout


def test_bootstrap_never_overwrites_existing_configuration(tmp_path):
    existing = {"configuracion.yaml": b"ollama:\n  url: http://127.0.0.1:1 # personal\r\n\xc3\xb1: kept\n"}
    root, data, result = _run_bootstrap(tmp_path, existing)
    assert result.returncode == 0, result.stdout + result.stderr
    assert (data / "configuracion.yaml").read_bytes() == existing["configuracion.yaml"]
    assert "Ya existe" in result.stdout and "no se modifica" in result.stdout



def test_bootstrap_reads_ollama_past_a_comment_in_column_zero(tmp_path):
    existing = {"configuracion.yaml": b"ollama:\n# comentario de la persona\n  url: http://127.0.0.1:2\n"}
    _, _, result = _run_bootstrap(tmp_path, existing)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "http://127.0.0.1:2" in result.stdout or "falta Ollama" in result.stdout

def _run_with_stubs(
    tmp_path: Path, stubs: dict[str, str], ollama_url: str = "http://127.0.0.1:1", install: bool = False,
):
    powershell = shutil.which("powershell.exe")
    if not powershell:
        pytest.skip("Requires Windows PowerShell.")
    root = tmp_path / "project"
    (root / "scripts").mkdir(parents=True)
    (root / "config").mkdir()
    shutil.copy(REPO / "scripts" / "bootstrap.ps1", root / "scripts")
    for name in ("configuracion.example.yaml", "secretos.example.yaml"):
        shutil.copy(REPO / "config" / name, root / "config")
    # Unreachable endpoint: the test never touches a real Ollama.
    template = root / "config" / "configuracion.example.yaml"
    template.write_text(
        template.read_text(encoding="utf-8").replace("http://127.0.0.1:11434", ollama_url), encoding="utf-8")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in stubs.items():
        (bin_dir / f"{name}.cmd").write_text("@echo off\r\n" + body + "\r\n", encoding="ascii")
    system32 = Path(os.environ["SystemRoot"]) / "System32"
    if install:
        # A python.exe of the new .venv that always fails: timeout.exe exits 1 on pip's arguments.
        (root / ".venv" / "Scripts").mkdir(parents=True)
        shutil.copy(system32 / "timeout.exe", root / ".venv" / "Scripts" / "python.exe")
    env = {**os.environ, "PATH": f"{bin_dir};{system32}", "AGENTE_LOCAL_DATA": str(tmp_path / "d")}
    return subprocess.run(
        [powershell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
         str(root / "scripts" / "bootstrap.ps1"), *([] if install else ["-SkipInstall"])],
        capture_output=True, text=True, env=env, timeout=120,
    )


def test_bootstrap_stderr_failing_pythons_give_friendly_message(tmp_path):
    result = _run_with_stubs(tmp_path, {
        "py": "echo No suitable Python runtime found 1>&2\r\nexit /b 1",
        "python": "echo Python was not found 1>&2\r\nexit /b 9009",
    })
    assert result.returncode != 0
    assert "Falta Python 3.12 o posterior" in result.stderr + result.stdout
    assert "NativeCommandError" not in result.stderr


def test_bootstrap_says_to_close_the_agent_when_the_environment_is_in_use(tmp_path):
    result = _run_with_stubs(tmp_path, {"py": 'if "%2"=="-m" exit /b 1\r\necho 3.12'}, install=True)
    assert result.returncode != 0
    assert "No se pudo crear .venv. Si hay un panel" in result.stderr + result.stdout


def test_bootstrap_stops_when_installing_the_dependencies_fails(tmp_path):
    result = _run_with_stubs(tmp_path, {"py": "echo 3.12"}, install=True)
    assert result.returncode != 0
    assert "No se pudieron instalar las dependencias" in result.stderr + result.stdout
    assert not (tmp_path / "d" / "configuracion.yaml").exists()
    assert "Siguiente paso" not in result.stdout


def test_every_dependency_is_locked_with_its_hash():
    project = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    declared = {
        re.match(r"[\w-]+", requirement)[0].lower()
        for requirement in project["dependencies"] + project["optional-dependencies"]["dev"]
    }
    lock = (REPO / "requirements.lock").read_text(encoding="utf-8")
    packages = re.findall(r"^([\w.-]+)==[^\n]*\\\n    --hash=sha256:", lock, re.MULTILINE)
    assert declared <= set(packages)
    assert len(packages) == len(re.findall(r"^[\w.-]+==", lock, re.MULTILINE))


def test_bootstrap_falls_back_to_python_when_py_fails(tmp_path):
    result = _run_with_stubs(tmp_path, {
        "py": "echo No suitable Python runtime found 1>&2\r\nexit /b 1",
        "python": "echo 3.12",
    })
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Python encontrado: python" in result.stdout


def test_bootstrap_accepts_newer_python_than_3_12(tmp_path):
    result = _run_with_stubs(tmp_path, {"py": "echo 3.13"})
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Python encontrado: py -3" in result.stdout


def test_bootstrap_rejects_python_older_than_3_12(tmp_path):
    result = _run_with_stubs(tmp_path, {"py": "echo 3.11", "python": "echo 3.10"})
    assert result.returncode != 0
    assert "Falta Python 3.12 o posterior" in result.stderr + result.stdout


def test_bootstrap_without_ollama_on_the_path_only_warns(tmp_path):
    result = _run_with_stubs(tmp_path, {"py": "echo 3.12"})
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Aviso: falta Ollama. Siguiente paso: instalarlo" in result.stdout


def test_bootstrap_with_ollama_not_answering_only_warns(tmp_path):
    result = _run_with_stubs(tmp_path, {"py": "echo 3.12", "ollama": "exit /b 0"})
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Aviso: Ollama no responde en http://127.0.0.1:1." in result.stdout


@pytest.mark.parametrize("url", ["http://ollama.example.invalid:11434", "http://192.0.2.1:11434", "no es una url"])
def test_bootstrap_does_not_probe_an_ollama_url_that_is_not_local(tmp_path, url):
    result = _run_with_stubs(tmp_path, {"py": "echo 3.12", "ollama": "exit /b 0"}, ollama_url=url)
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"Aviso: la URL de Ollama ({url}) no es local; no se comprueba." in result.stdout
    assert "Ollama no responde" not in result.stdout and "Ollama responde" not in result.stdout


@pytest.mark.parametrize("url", ["http://localhost:1", "http://[::1]:1"])
def test_bootstrap_still_probes_loopback_ollama_urls(tmp_path, url):
    result = _run_with_stubs(tmp_path, {"py": "echo 3.12", "ollama": "exit /b 0"}, ollama_url=url)
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"Aviso: Ollama no responde en {url}." in result.stdout
