param([switch]$SkipInstall)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $root

# 1. Python 3.12 o posterior
$pythonCommand = $null
if (Get-Command py -ErrorAction SilentlyContinue) {
    & py -3.12 --version *> $null
    if ($LASTEXITCODE -eq 0) { $pythonCommand = @("py", "-3.12") }
}
if (-not $pythonCommand -and (Get-Command python -ErrorAction SilentlyContinue)) {
    $version = (& python -c "import sys; print('%d.%d' % sys.version_info[:2])") 2>$null
    if ($version -match '^(\d+)\.(\d+)$' -and ([int]$Matches[1] -gt 3 -or ([int]$Matches[1] -eq 3 -and [int]$Matches[2] -ge 12))) {
        $pythonCommand = @("python")
    }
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
$runtime = Join-Path $dataRoot "MonthlyCloseAgent\runtime.json"
$settings = Join-Path $root "config\settings.yaml"

function Copy-Template([string]$Template, [string]$Target) {
    if (Test-Path -LiteralPath $Target) {
        Write-Host "Ya existe $Target, no se modifica"
        return
    }
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $Target) | Out-Null
    Copy-Item -LiteralPath (Join-Path $root $Template) -Destination $Target
    Write-Host "Creado $Target"
}
Copy-Template "config\monthly-close.example.json" $runtime
Copy-Template "config\settings.example.yaml" $settings

# 4. Ollama y Tesseract: solo informan
$ollamaUrl = "http://127.0.0.1:11434"
$ollamaModel = "qwen2.5:7b"
try {
    $runtimeConfig = Get-Content -Raw -LiteralPath $runtime | ConvertFrom-Json
    if ($runtimeConfig.ollama_url) { $ollamaUrl = [string]$runtimeConfig.ollama_url }
    if ($runtimeConfig.ollama_model) { $ollamaModel = [string]$runtimeConfig.ollama_model }
} catch {
    Write-Host "Aviso: no se pudo leer $runtime; se usan los valores de la plantilla."
}
if (-not (Get-Command ollama -ErrorAction SilentlyContinue)) {
    Write-Host "Aviso: falta Ollama. Siguiente paso: instalarlo (docs/configuracion.md#2-ollama)"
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
