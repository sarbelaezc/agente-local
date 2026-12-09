from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest


@pytest.mark.parametrize("model,scan_code,read_only,panel_mode,code,scanned,opened,network", [
    ("local-test", 7, True, "existing", 7, True, False, None),
    ("missing-model", 0, False, "existing", 1, False, False, None),
    ("local-test", 0, False, "existing", 0, True, True, None),
    ("local-test", 7, False, "existing", 7, True, True, None),
    ("local-test", 0, False, "start", 0, True, True, None),
    ("local-test", 0, False, "wrong", 1, True, False, None),
    ("local-test", 7, False, "wrong", 7, True, False, None),
    # import -Red: what listens on the panel ports (8766 local, 8767 network).
    ("local-test", 0, False, "start", 0, True, True, "none"),
    ("local-test", 0, False, "existing", 0, True, True, "shared"),
    ("local-test", 0, False, "existing", 1, False, False, "local"),
    ("local-test", 0, False, "existing", 1, False, False, "other"),
    ("local-test", 0, False, "existing", 1, True, False, "late"),
])
def test_powershell_launcher_reuses_service_and_preserves_scan_result(
    tmp_path, model, scan_code, read_only, panel_mode, code, scanned, opened, network,
):
    powershell = shutil.which("powershell.exe")
    if not powershell:
        pytest.skip("Requires Windows PowerShell.")
    root = tmp_path / "project with spaces"
    scripts = root / "scripts"
    scripts.mkdir(parents=True)
    original = Path(__file__).parents[2] / "scripts" / "agente-local.ps1"
    script = scripts / original.name
    script.write_text(
        original.read_text().replace(".venv\\Scripts\\python.exe", ".venv\\Scripts\\python.ps1")
        .replace("function Get-PanelContent {", "function Unused-PanelContent {"),
        encoding="utf-8",
    )
    fake = root / ".venv" / "Scripts" / "python.ps1"
    fake.parent.mkdir(parents=True)
    fake.write_text(
        """if ($args -contains 'shared.config') {
    # The Ollama URL and model of configuracion.yaml, as shared.config prints them.
    Get-Content -LiteralPath (Join-Path $PSScriptRoot '..\\..\\ollama-settings.txt')
    exit 0
}
if ($args -contains 'check-config') {
    $args | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $env:LOCALAPPDATA 'check.json')
}
if ($args -contains 'scan') {
    $args | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $env:LOCALAPPDATA 'scan.json')
    @{host=$env:OLLAMA_HOST; models=$env:OLLAMA_MODELS} | ConvertTo-Json |
        Set-Content -LiteralPath (Join-Path $env:LOCALAPPDATA 'ollama-env.json')
    exit """ + str(scan_code) + """
}
exit 0
""", encoding="utf-8",
    )

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = json.dumps({"models": [{"name": "local-test"}]}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    data = root / ".local" / "MonthlyCloseAgent"
    data.mkdir(parents=True)
    (root / "ollama-settings.txt").write_text(
        f"http://127.0.0.1:{server.server_port}\n{model}\n", encoding="utf-8")
    harness = root / "harness.ps1"
    harness.write_text(
        """$script:probes = 0
function Get-PanelContent {
    $script:probes++
    if ($env:PANEL_MODE -eq 'start' -and $script:probes -eq 1) {
        throw [System.Net.WebException]::new(
            'Refused', [System.Net.WebExceptionStatus]::ConnectFailure)
    }
    if ($env:PANEL_MODE -eq 'wrong') { return '<title>Other</title>' }
    return '<title>Cierre mensual - Panel local</title>'
}
function Get-NetTCPConnection {
    param($State, $LocalPort, $ErrorAction)
    $mode = $env:PANEL_NETWORK
    if ($mode -eq 'late') {
        $mode = if (Test-Path (Join-Path $env:LOCALAPPDATA 'scan.json')) { 'local' } else { 'none' }
    }
    if ($LocalPort -eq 8766 -and $mode -in @('shared', 'local', 'other')) { [PSCustomObject]@{OwningProcess=10} }
    if ($LocalPort -eq 8767 -and $mode -eq 'shared') { [PSCustomObject]@{OwningProcess=10} }
    if ($LocalPort -eq 8767 -and $mode -eq 'other') { [PSCustomObject]@{OwningProcess=20} }
}
function Start-Process {
    param($FilePath, $ArgumentList, $WorkingDirectory, [switch]$PassThru)
    if ($FilePath -eq 'http://127.0.0.1:8766') {
        Set-Content -LiteralPath (Join-Path $env:LOCALAPPDATA 'opened') -Value $FilePath
    } else {
        Set-Content -LiteralPath (Join-Path $env:LOCALAPPDATA 'panel-started') -Value $ArgumentList
        return [PSCustomObject]@{HasExited=$false; Id=-1}
    }
}
& (Join-Path $PSScriptRoot 'scripts\\agente-local.ps1') import """ +
        "-Start 2026-01-01 -End 2026-11-01" + (" -ReadOnly" if read_only else "") + (" -Red" if network else "")
        + "\nexit $LASTEXITCODE\n",
        encoding="utf-8",
    )
    try:
        result = subprocess.run(
            [
                powershell, "-NoProfile", "-ExecutionPolicy", "RemoteSigned",
                "-File", str(harness),
            ],
            env=os.environ | {"LOCALAPPDATA": str(root), "PANEL_MODE": panel_mode, "AGENTE_LOCAL_DATA": "",
                              "PANEL_NETWORK": network or ""}, capture_output=True,
            text=True, timeout=30,
        )
        assert result.returncode == code, result.stderr
        assert (root / "scan.json").exists() is scanned
        # Ollama is started and checked by the launcher, after the gate. Only an -Red
        # refusal stops before running check-config.
        assert (root / "check.json").exists() is not bool(network and not scanned)
        if (root / "check.json").exists():
            assert "--skip-ollama" in json.loads((root / "check.json").read_text(encoding="utf-8-sig"))
        assert (root / "opened").exists() is opened
        if network and opened:
            # The codes appear where the panel runs, which -Red opens in its own window.
            where = "ventana del panel" if panel_mode == "start" else "terminal donde se abrio el panel"
            assert f"codigos de emparejamiento aparecen en la {where}" in result.stdout
        assert (root / "panel-started").exists() is (panel_mode == "start" and scanned)
        if panel_mode == "start":
            started = (root / "panel-started").read_text(encoding="utf-8-sig")
            assert ("--lan" in started) is bool(network)
        if network and not scanned:  # stops before starting anything
            assert "ejecuta import sin -Red" in "".join(result.stderr.split("\n")).replace("\r", "")
            assert "Ollama" not in result.stdout
        else:
            # Only the run log keeps it; the terminal shows what needs the person.
            assert "Usando Ollama existente" not in result.stdout
            [log] = (data / "logs").glob("*.log")
            assert "Usando Ollama existente" in log.read_text(encoding="utf-8-sig")
        assert "Cerrando la instancia" not in result.stdout
        if scanned:
            args = json.loads((root / "scan.json").read_text(encoding="utf-8-sig"))
            expected = ["--start", "2026-01-01", "--end", "2026-11-01"]
            if read_only:
                expected.append("--read-only")
            assert args[-len(expected):] == expected
            assert "--lan" not in args  # only the panel opens to the network, never the scan
            ollama_env = json.loads(
                (root / "ollama-env.json").read_text(encoding="utf-8-sig")
            )
            assert ollama_env == {
                "host": f"http://127.0.0.1:{server.server_port}",
                "models": os.environ.get("OLLAMA_MODELS"),
            }
        assert thread.is_alive()
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


@pytest.mark.parametrize("arguments,expected", [
    (["owner-account", "-Owner", "titular2", "-Suffix", "1234"],
     ["owner-account", "--owner", "titular2", "--suffix", "1234"]),
    (["summary", "-Month", "2026-03", "-Owner", "hogar"],
     ["summary", "--month", "2026-03", "--owner", "hogar"]),
    (["serve"], ["serve"]),
    (["serve", "-Port", "8800"], ["serve", "--port", "8800"]),
    (["login", "-Mailbox", "titular2"], ["login", "--mailbox", "titular2"]),
    (["merge-category", "-FromCategory", "Predial", "-ToCategory", "Vivienda"],
     ["merge-category", "--from", "Predial", "--to", "Vivienda"]),
    (["payroll-deduction", "-Owner", "titular1", "-Suffix", "1234"],
     ["payroll-deduction", "--owner", "titular1", "--suffix", "1234"]),
])
def test_household_commands_pass_arguments_without_ollama(tmp_path, arguments, expected):
    powershell = shutil.which("powershell.exe")
    if not powershell:
        pytest.skip("Requires Windows PowerShell.")
    root = tmp_path / "project"
    (root / "scripts").mkdir(parents=True)
    original = Path(__file__).parents[2] / "scripts" / "agente-local.ps1"
    (root / "scripts" / original.name).write_text(
        original.read_text().replace(".venv\\Scripts\\python.exe", ".venv\\Scripts\\python.ps1"),
        encoding="utf-8",
    )
    fake = root / ".venv" / "Scripts" / "python.ps1"
    fake.parent.mkdir(parents=True)
    fake.write_text(
        "$args | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $env:LOCALAPPDATA 'args.json')\n"
        "exit 0\n", encoding="utf-8",
    )
    # The fake Python prints no Ollama settings: a command that needed Ollama would stop first.
    result = subprocess.run(
        [powershell, "-NoProfile", "-ExecutionPolicy", "RemoteSigned",
         "-File", str(root / "scripts" / original.name), *arguments],
        env=os.environ | {"LOCALAPPDATA": str(root)}, capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert "Ollama" not in result.stdout
    args = json.loads((root / "args.json").read_text(encoding="utf-8-sig"))
    assert args[3] == expected[0]
    for flag, value in zip(expected[1::2], expected[2::2]):
        assert str(args[args.index(flag) + 1]) == value  # -Port arrives as a number


@pytest.mark.parametrize("owner,suffix", [("titular2", "12a4"), ("otra", "1234"), ("titular0", "1234")])
def test_launcher_rejects_invalid_owner_or_account_suffix(tmp_path, owner, suffix):
    powershell = shutil.which("powershell.exe")
    if not powershell:
        pytest.skip("Requires Windows PowerShell.")
    script = Path(__file__).parents[2] / "scripts" / "agente-local.ps1"
    result = subprocess.run(
        [powershell, "-NoProfile", "-ExecutionPolicy", "RemoteSigned", "-File", str(script),
         "owner-account", "-Owner", owner, "-Suffix", suffix, "-DataDir", str(tmp_path / "datos")],
        capture_output=True, text=True, timeout=30,
    )
    # Rejected while binding the parameters, before the launcher creates anything.
    assert result.returncode != 0
    assert not (tmp_path / "datos").exists()


@pytest.mark.parametrize("arguments", [["import", "-ReadOnly"], ["scan"], ["scheduled"]])
def test_only_commands_that_open_a_panel_accept_the_network(tmp_path, arguments):
    powershell = shutil.which("powershell.exe")
    if not powershell:
        pytest.skip("Requires Windows PowerShell.")
    script = Path(__file__).parents[2] / "scripts" / "agente-local.ps1"
    result = subprocess.run(
        [powershell, "-NoProfile", "-ExecutionPolicy", "RemoteSigned", "-File", str(script), *arguments,
         "-Red", "-DataDir", str(tmp_path / "datos")],
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode != 0 and "-Red solo aplica" in result.stderr
    assert not (tmp_path / "datos").exists()


@pytest.mark.parametrize("arguments", [["import"], ["summary", "-Month", "2026-03"], ["invoices"]])
def test_only_serve_accepts_a_port(tmp_path, arguments):
    powershell = shutil.which("powershell.exe")
    if not powershell:
        pytest.skip("Requires Windows PowerShell.")
    script = Path(__file__).parents[2] / "scripts" / "agente-local.ps1"
    result = subprocess.run(
        [powershell, "-NoProfile", "-ExecutionPolicy", "RemoteSigned", "-File", str(script), *arguments,
         "-Port", "8800", "-DataDir", str(tmp_path / "datos")],
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode != 0 and "-Port solo aplica a serve" in result.stderr
    assert not (tmp_path / "datos").exists()


@pytest.mark.parametrize("rule,category,warnings", [
    (True, "Private", []),
    (False, "Private", ["Falta la regla del firewall"]),
    (True, "Public", ["La red 'Cafe' es Public"]),
])
def test_the_network_warns_when_other_devices_could_not_reach_the_panel(tmp_path, rule, category, warnings):
    powershell = shutil.which("powershell.exe")
    if not powershell:
        pytest.skip("Requires Windows PowerShell.")
    root = tmp_path / "project"
    (root / "scripts").mkdir(parents=True)
    original = Path(__file__).parents[2] / "scripts" / "agente-local.ps1"
    (root / "scripts" / original.name).write_text(
        original.read_text(encoding="utf-8-sig").replace(".venv\\Scripts\\python.exe", ".venv\\Scripts\\python.ps1"),
        encoding="utf-8",
    )
    fake = root / ".venv" / "Scripts" / "python.ps1"
    fake.parent.mkdir(parents=True)
    fake.write_text(
        "$args | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $env:LOCALAPPDATA 'args.json')\n"
        "exit 0\n", encoding="utf-8",
    )
    # Stand-ins for the firewall and network cmdlets: no real setting is read or changed.
    harness = root / "harness.ps1"
    harness.write_text(
        "function Get-NetFirewallRule { param($DisplayName, $ErrorAction)\n"
        "    if ($env:RULE -eq '1') { [PSCustomObject]@{DisplayName=$DisplayName} } }\n"
        "function Get-NetConnectionProfile { [PSCustomObject]@{Name='Cafe'; NetworkCategory=$env:CATEGORY} }\n"
        "& (Join-Path $PSScriptRoot 'scripts\\agente-local.ps1') serve -Red\n"
        "exit $LASTEXITCODE\n", encoding="utf-8",
    )
    result = subprocess.run(
        [powershell, "-NoProfile", "-ExecutionPolicy", "RemoteSigned", "-File", str(harness)],
        env=os.environ | {"LOCALAPPDATA": str(root), "AGENTE_LOCAL_DATA": "",
                          "RULE": "1" if rule else "0", "CATEGORY": category},
        capture_output=True, text=True, timeout=30,
    )
    # A warning, never a stop: another rule may already let the devices in.
    assert result.returncode == 0, result.stderr
    assert "--lan" in json.loads((root / "args.json").read_text(encoding="utf-8-sig"))
    output = " ".join((result.stdout + result.stderr).split())
    for warning in warnings:
        assert warning in output
    if not warnings:
        assert "ADVERTENCIA" not in output and "WARNING" not in output


def test_launcher_rejects_an_invalid_mailbox_name(tmp_path):
    powershell = shutil.which("powershell.exe")
    if not powershell:
        pytest.skip("Requires Windows PowerShell.")
    script = Path(__file__).parents[2] / "scripts" / "agente-local.ps1"
    result = subprocess.run(
        [powershell, "-NoProfile", "-ExecutionPolicy", "RemoteSigned", "-File", str(script),
         "login", "-Mailbox", "..\fuera"],
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode != 0


def test_launcher_signs_in_to_the_invoice_mailbox_with_its_own_log(tmp_path):
    powershell = shutil.which("powershell.exe")
    if not powershell:
        pytest.skip("Requires Windows PowerShell.")
    root = tmp_path / "project"
    (root / "scripts").mkdir(parents=True)
    (root / "config").mkdir()
    (root / "config" / "settings.yaml").write_text("invoices: {}\n", encoding="utf-8")
    original = Path(__file__).parents[2] / "scripts" / "agente-local.ps1"
    (root / "scripts" / original.name).write_text(
        original.read_text(encoding="utf-8-sig").replace(".venv\\Scripts\\python.exe", ".venv\\Scripts\\python.ps1"),
        encoding="utf-8",
    )
    fake = root / ".venv" / "Scripts" / "python.ps1"
    fake.parent.mkdir(parents=True)
    fake.write_text(
        "$args | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $env:LOCALAPPDATA 'args.json')\n"
        "exit 0\n", encoding="utf-8",
    )
    data = tmp_path / "datos"
    result = subprocess.run(
        [powershell, "-NoProfile", "-ExecutionPolicy", "RemoteSigned",
         "-File", str(root / "scripts" / original.name), "login", "-Mailbox", "facturas"],
        env=os.environ | {"LOCALAPPDATA": str(root), "AGENTE_LOCAL_DATA": str(data)},
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stderr
    args = json.loads((root / "args.json").read_text(encoding="utf-8-sig"))
    assert args[2] == "mail_invoices.main" and "--login" in args and "monthly_close.main" not in args
    log = Path(args[args.index("--log-file") + 1])
    assert log.parent == data / "MailInvoiceAgent" / "logs" and log.name.endswith("-login.log")


def run_copied_script(tmp_path, name, *arguments, local_data):
    """Run a copy of a script in a temporary project whose Python only records its arguments."""
    powershell = shutil.which("powershell.exe")
    if not powershell:
        pytest.skip("Requires Windows PowerShell.")
    root = tmp_path / "project"
    fake = root / ".venv" / "Scripts" / "python.ps1"
    fake.parent.mkdir(parents=True)
    # Not Set-Content: -WhatIf would suppress it.
    fake.write_text(
        "[IO.File]::WriteAllText((Join-Path $env:LOCALAPPDATA 'args.json'), ($args | ConvertTo-Json))\n"
        "exit 0\n", encoding="utf-8",
    )
    script = root / "scripts" / name
    script.parent.mkdir()
    original = Path(__file__).parents[2] / "scripts" / name
    script.write_text(
        original.read_text(encoding="utf-8-sig").replace(".venv\\Scripts\\python.exe", ".venv\\Scripts\\python.ps1"),
        encoding="utf-8",
    )
    result = subprocess.run(
        [powershell, "-NoProfile", "-ExecutionPolicy", "RemoteSigned", "-File", str(script), *arguments],
        env=os.environ | {"LOCALAPPDATA": str(root), "AGENTE_LOCAL_DATA": local_data},
        capture_output=True, text=True, timeout=60,
    )
    assert result.returncode == 0, result.stderr
    args = json.loads((root / "args.json").read_text(encoding="utf-8-sig"))
    return root, args[args.index("--data-dir") + 1], result.stdout


@pytest.mark.parametrize("name,arguments", [
    ("agente-local.ps1", ["serve"]), ("register-monthly-close.ps1", ["-WhatIf"]),
])
def test_scripts_keep_the_close_where_agente_local_data_says(tmp_path, name, arguments):
    data = tmp_path / "datos fuera"
    root, used, output = run_copied_script(tmp_path, name, *arguments, local_data=f" {data} ")
    assert Path(used) == data / "MonthlyCloseAgent"
    assert not (root / ".local").exists()
    if name.startswith("register"):
        assert str(data / "MonthlyCloseAgent") in output  # the task keeps the same folder


@pytest.mark.parametrize("name,arguments", [
    ("agente-local.ps1", ["serve"]), ("register-monthly-close.ps1", ["-WhatIf"]),
])
def test_scripts_default_to_the_project_folder_and_respect_an_explicit_one(tmp_path, name, arguments):
    root, used, _ = run_copied_script(tmp_path / "a", name, *arguments, local_data="")
    assert Path(used) == root / ".local" / "MonthlyCloseAgent"
    explicit = tmp_path / "explicita"
    _, used, _ = run_copied_script(
        tmp_path / "b", name, *arguments, "-DataDir", str(explicit), local_data=str(tmp_path / "otra"),
    )
    assert Path(used) == explicit


def _launcher_with_ollama(tmp_path, arguments):
    """Run the launcher with a fake Python and a fake Ollama listing the configured model."""
    powershell = shutil.which("powershell.exe")
    if not powershell:
        pytest.skip("Requires Windows PowerShell.")
    root = tmp_path / "project"
    (root / "scripts").mkdir(parents=True)
    original = Path(__file__).parents[2] / "scripts" / "agente-local.ps1"
    # The script's own panel probe would reach a real panel on port 8766; the harness answers instead.
    (root / "scripts" / original.name).write_text(
        original.read_text().replace(".venv\\Scripts\\python.exe", ".venv\\Scripts\\python.ps1")
        .replace("function Get-PanelContent {", "function Unused-PanelContent {"),
        encoding="utf-8",
    )
    fake = root / ".venv" / "Scripts" / "python.ps1"
    fake.parent.mkdir(parents=True)
    fake.write_text(
        "if ($args -contains 'shared.config') {\n"
        "    Get-Content -LiteralPath (Join-Path $PSScriptRoot '..\\..\\ollama-settings.txt')\n    exit 0\n}\n"
        "if ($args -contains 'check-config') { exit 0 }\n"
        "$args | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $env:LOCALAPPDATA 'args.json')\n"
        "exit 0\n", encoding="utf-8",
    )
    asked = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            asked.append(self.path)
            body = json.dumps({"models": [{"name": "local-test"}]}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    (root / "ollama-settings.txt").write_text(
        f"http://127.0.0.1:{server.server_port}\nlocal-test\n", encoding="utf-8")
    # Import opens the panel afterwards: a harness answers for it.
    harness = root / "harness.ps1"
    harness.write_text(
        "function Get-PanelContent { return '<title>Cierre mensual - Panel local</title>' }\n"
        "function Start-Process { param($FilePath, $ArgumentList, $WorkingDirectory, [switch]$PassThru) }\n"
        "& (Join-Path $PSScriptRoot 'scripts\\agente-local.ps1') " + " ".join(arguments)
        + "\nexit $LASTEXITCODE\n", encoding="utf-8",
    )
    try:
        result = subprocess.run(
            [powershell, "-NoProfile", "-ExecutionPolicy", "RemoteSigned", "-File", str(harness)],
            env=os.environ | {"LOCALAPPDATA": str(root), "AGENTE_LOCAL_DATA": ""},
            capture_output=True, text=True, timeout=30,
        )
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
    args_file = root / "args.json"
    args = json.loads(args_file.read_text(encoding="utf-8-sig")) if args_file.exists() else None
    result.ollama_requests = len(asked)
    return result, args


def test_evaluate_model_passes_the_case_set_and_uses_ollama(tmp_path):
    result, args = _launcher_with_ollama(tmp_path, ["evaluate-model", "-Cases", "real"])
    assert result.returncode == 0, result.stderr
    assert args[3] == "evaluate-model" and args[args.index("--cases") + 1] == "real"


def test_invoice_evaluation_uses_ollama_and_the_invoice_log(tmp_path):
    result, args = _launcher_with_ollama(tmp_path, ["invoices-evaluate-model", "-Cases", "synthetic"])
    assert result.returncode == 0, result.stderr
    assert args[2] == "mail_invoices.main" and "--evaluate-model" in args and result.ollama_requests > 0
    assert args[args.index("--cases") + 1] == "synthetic"
    log = Path(args[args.index("--log-file") + 1])
    assert log.parent.parts[-2:] == ("MailInvoiceAgent", "logs") and log.name.endswith("-evaluate-model.log")


def test_invoice_capture_reads_without_starting_ollama(tmp_path):
    result, args = _launcher_with_ollama(tmp_path, ["invoices-capture-cases"])
    assert result.returncode == 0, result.stderr
    assert args[2] == "mail_invoices.main" and "--capture-cases" in args
    assert Path(args[args.index("--log-file") + 1]).name.endswith("-capture-cases.log")
    assert result.ollama_requests == 0


@pytest.mark.parametrize("arguments", [["invoices-capture-cases", "-Cases", "real"], ["import", "-Cases", "real"]])
def test_cases_fails_outside_the_evaluations(tmp_path, arguments):
    result, args = _launcher_with_ollama(tmp_path, arguments)
    assert result.returncode != 0 and args is None
    assert "-Cases" in result.stderr


def test_import_save_cases_passes_it_to_the_scan(tmp_path):
    result, args = _launcher_with_ollama(tmp_path, ["import", "-SaveCases"])
    assert result.returncode == 0, result.stderr
    assert args[3] == "scan" and "--save-cases" in args


@pytest.mark.parametrize("arguments", [["scan", "-SaveCases"], ["summary", "-SaveCases"], ["import", "-ReadOnly", "-SaveCases"]])
def test_save_cases_fails_outside_import(tmp_path, arguments):
    result, args = _launcher_with_ollama(tmp_path, arguments)
    assert result.returncode != 0 and args is None
    assert "-SaveCases" in result.stderr


def test_evaluate_model_requires_ollama(tmp_path):
    powershell = shutil.which("powershell.exe")
    if not powershell:
        pytest.skip("Requires Windows PowerShell.")
    root = tmp_path / "project"
    (root / "scripts").mkdir(parents=True)
    original = Path(__file__).parents[2] / "scripts" / "agente-local.ps1"
    (root / "scripts" / original.name).write_text(
        original.read_text().replace(".venv\\Scripts\\python.exe", ".venv\\Scripts\\python.ps1"),
        encoding="utf-8",
    )
    fake = root / ".venv" / "Scripts" / "python.ps1"
    fake.parent.mkdir(parents=True)
    fake.write_text(
        "$args | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $env:LOCALAPPDATA 'args.json')\nexit 0\n",
        encoding="utf-8",
    )
    # The fake Python prints no Ollama settings: a command that needs Ollama stops before running.
    result = subprocess.run(
        [powershell, "-NoProfile", "-ExecutionPolicy", "RemoteSigned",
         "-File", str(root / "scripts" / original.name), "evaluate-model"],
        env=os.environ | {"LOCALAPPDATA": str(root)}, capture_output=True, text=True, timeout=30,
    )
    assert result.returncode != 0 and "ollama" in result.stderr
    # Only the Ollama settings lookup ran, never the command itself.
    assert "evaluate-model" not in (root / "args.json").read_text(encoding="utf-8-sig")
