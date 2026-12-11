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
    if ($LASTEXITCODE -ne 0) { throw "No se pudo crear .venv. Si hay un panel u otro comando del agente abierto, ciérralo con Ctrl+C en su terminal y repite" }
    # Versiones exactas con su hash: pip rechaza cualquier archivo distinto al probado.
    .venv\Scripts\python.exe -m pip install --require-hashes -r requirements.lock
    if ($LASTEXITCODE -ne 0) { throw "No se pudieron instalar las dependencias" }
    .venv\Scripts\python.exe -m pip install --no-deps --no-build-isolation -e .
    if ($LASTEXITCODE -ne 0) { throw "No se pudo instalar el proyecto" }
    .venv\Scripts\python.exe -m playwright install chromium
    if ($LASTEXITCODE -ne 0) { throw "No se pudo instalar Chromium para las pruebas del panel" }
}

# 3. Configuración inicial desde las plantillas, sin sobrescribir nada
$dataRoot = $env:AGENTE_LOCAL_DATA
if ($dataRoot -and $dataRoot.Trim()) { $dataRoot = $dataRoot.Trim() } else { $dataRoot = Join-Path $root ".local" }
$config = Join-Path $dataRoot "configuracion.yaml"

function Copy-Template([string]$Template, [string]$Target) {
    if (Test-Path -LiteralPath $Target) {
        Write-Host "Ya existe $Target, no se modifica"
        return
    }
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $Target) | Out-Null
    Copy-Item -LiteralPath (Join-Path $root $Template) -Destination $Target
    Write-Host "Creado $Target"
}
Copy-Template "config\configuracion.example.yaml" $config

# 4. Ollama y Tesseract: solo informan
# Only the two plain values of the ollama section are read here; Python validates the whole file.
function Get-OllamaValue([string]$Path, [string]$Key, [string]$Default) {
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { return $Default }
    $inOllama = $false
    foreach ($line in Get-Content -LiteralPath $Path -Encoding UTF8) {
        # A comment in column 0 does not end the section.
        if ($line -match '^[^\s#]') { $inOllama = $line -match '^ollama:\s*(#.*)?$' ; continue }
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
        # Ollama lists a model pulled without a tag as name:latest.
        $tagged = { param($Name) if ($Name -like "*:*") { $Name } else { "${Name}:latest" } }
        $names = @($tags.models | ForEach-Object { & $tagged $_.name })
        if ($names -notcontains (& $tagged $ollamaModel)) {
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
