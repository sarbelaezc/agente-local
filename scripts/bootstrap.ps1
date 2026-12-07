param([switch]$SkipInstall)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $root

# 1. Python 3.12 o posterior
# Las sondas toleran stderr y códigos de salida distintos de cero: en Windows
# PowerShell 5.1 una línea en stderr de un ejecutable nativo aborta con "Stop".
function Get-PythonVersion([string[]]$Command) {
    $previous = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $arguments = @($Command | Select-Object -Skip 1)
        $output = & $Command[0] @arguments -c "import sys; print('%d.%d' % sys.version_info[:2])" 2>&1
        if ($LASTEXITCODE -ne 0) { return $null }
        foreach ($line in @($output)) {
            if ("$line".Trim() -match '^(\d+)\.(\d+)$') { return [version]"$($Matches[1]).$($Matches[2])" }
        }
    } catch {
        return $null
    } finally {
        $ErrorActionPreference = $previous
    }
    return $null
}
$pythonCommand = $null
foreach ($candidate in @(@("py", "-3"), @("python"))) {
    if (-not (Get-Command $candidate[0] -ErrorAction SilentlyContinue)) { continue }
    $found = Get-PythonVersion $candidate
    if ($found -and $found -ge [version]"3.12") { $pythonCommand = $candidate; break }
}
if (-not $pythonCommand) {
    throw "Falta Python 3.12 o posterior: https://www.python.org/downloads/windows/"
}
Write-Host "Python encontrado: $($pythonCommand -join ' ')"

# 2. Instalación
if (-not $SkipInstall) {
    $pythonArguments = @($pythonCommand | Select-Object -Skip 1)
    & $pythonCommand[0] @pythonArguments -m venv .venv
    if ($LASTEXITCODE -ne 0) { throw "No se pudo crear .venv" }
    .venv\Scripts\python.exe -m pip install --upgrade pip
    .venv\Scripts\python.exe -m pip install -e ".[dev]"
    .venv\Scripts\python.exe -m playwright install chromium
}

# 3. Configuración inicial desde las plantillas, sin sobrescribir nada
$dataRoot = $env:AGENTE_LOCAL_DATA
if ($dataRoot -and $dataRoot.Trim()) { $dataRoot = $dataRoot.Trim() } else { $dataRoot = Join-Path $root ".local" }
$config = Join-Path $dataRoot "configuracion.yaml"
# Former files that migrate-config moves into configuracion.yaml and secretos.yaml.
$formerFiles = @(
    (Join-Path $dataRoot "MonthlyCloseAgent\runtime.json"),
    (Join-Path $dataRoot "MonthlyCloseAgent\statements.json"),
    (Join-Path $dataRoot "MonthlyCloseAgent\credit_ledgers.json"),
    (Join-Path $root "config\settings.yaml")
) | Where-Object { Test-Path -LiteralPath $_ -PathType Leaf }

function Copy-Template([string]$Template, [string]$Target) {
    if (Test-Path -LiteralPath $Target) {
        Write-Host "Ya existe $Target, no se modifica"
        return
    }
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $Target) | Out-Null
    Copy-Item -LiteralPath (Join-Path $root $Template) -Destination $Target
    Write-Host "Creado $Target"
}
if (-not (Test-Path -LiteralPath $config) -and $formerFiles) {
    # A new file from the template would stop migrate-config, which never overwrites.
    Write-Host "Hay configuracion anterior ($((@($formerFiles) | ForEach-Object { Split-Path $_ -Leaf }) -join ', ')). Siguiente paso: .\scripts\agente-local.ps1 migrate-config (docs/configuracion.md#migrar-la-configuración-anterior)"
} else {
    Copy-Template "config\configuracion.example.yaml" $config
}

# 4. Ollama y Tesseract: solo informan
# Only the two plain values of the ollama section are read here; Python validates the whole file.
function Get-OllamaValue([string]$Path, [string]$Key, [string]$Default) {
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { return $Default }
    $inOllama = $false
    foreach ($line in Get-Content -LiteralPath $Path -Encoding UTF8) {
        if ($line -match '^\S') { $inOllama = $line -match '^ollama:\s*(#.*)?$' ; continue }
        if ($inOllama -and $line -match "^\s+$($Key):\s*(.*?)\s*(#.*)?$") { return $Matches[1].Trim('"', "'") }
    }
    return $Default
}
$ollamaUrl = Get-OllamaValue $config "url" "http://127.0.0.1:11434"
$ollamaModel = Get-OllamaValue $config "model" "qwen2.5:7b"
$ollamaIsLocal = $false
try { $uri = [System.Uri]$ollamaUrl; $ollamaIsLocal = $uri.IsAbsoluteUri -and $uri.IsLoopback -and @("http", "https") -contains $uri.Scheme } catch { }
if (-not (Get-Command ollama -ErrorAction SilentlyContinue)) {
    Write-Host "Aviso: falta Ollama. Siguiente paso: instalarlo (docs/configuracion.md#2-ollama)"
} elseif (-not $ollamaIsLocal) {
    Write-Host "Aviso: la URL de Ollama ($ollamaUrl) no es local; no se comprueba. Siguiente paso: revisar ollama.url en configuracion.yaml"
} else {
    try {
        $tags = Invoke-RestMethod -Uri ($ollamaUrl.TrimEnd("/") + "/api/tags") -TimeoutSec 5
        $names = @($tags.models | ForEach-Object { $_.name })
        if ($names -notcontains $ollamaModel) {
            Write-Host "Aviso: falta el modelo $ollamaModel. Siguiente paso: ollama pull $ollamaModel (docs/configuracion.md#2-ollama)"
        } else {
            Write-Host "Ollama responde y tiene el modelo $ollamaModel"
        }
    } catch {
        Write-Host "Aviso: Ollama no responde en $ollamaUrl. Siguiente paso: iniciarlo (docs/configuracion.md#2-ollama)"
    }
}
if (-not (Get-Command tesseract -ErrorAction SilentlyContinue)) {
    Write-Host "Aviso: falta Tesseract (solo para PDF escaneados). Siguiente paso: instalarlo si lo necesitas (docs/configuracion.md#9-ocr-para-pdf-escaneados-opcional)"
}

Write-Host "Siguiente paso: docs/configuracion.md#3-elegir-buzones"
