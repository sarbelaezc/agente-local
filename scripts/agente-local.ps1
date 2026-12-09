# Lanzador unico: cierre mensual y facturas. Inicia Ollama solo si el comando lo
# necesita y no esta activo; al terminar cierra unicamente el proceso que inicio.
param(
    [Parameter(Position = 0)]
    [ValidateSet(
        "serve", "login", "check-config", "pilot", "scan", "import", "summary", "scheduled", "invoices", "invoices-cleanup", "invoices-check-config",
        "invoices-capture-cases", "invoices-evaluate-model",
        "owner-account", "payroll-deduction", "merge-category", "evaluate-model",
        "devices", "lan-firewall"
    )]
    [string]$Command = "serve",
    [string]$DataDir,
    # titular1, titular2… (as many as monthly_close.owners declares) or hogar; Python checks it.
    [ValidatePattern("^(titular[1-9][0-9]?|hogar)$")]
    [string]$Owner,
    [ValidatePattern("^\d{4}$")]
    [string]$Suffix,
    [ValidatePattern("^[a-z][a-z0-9-]{1,30}$")]
    [string]$Mailbox,
    [string]$FromCategory,
    [string]$ToCategory,
    [string]$Start,
    [string]$End,
    [string]$Month,
    [int]$Port = 8766,
    [switch]$ReadOnly,
    [switch]$ReprocessEmpty,
    # import: also keep the notices the model reads, for evaluate-model.
    [switch]$SaveCases,
    # evaluate-model / invoices-evaluate-model: which cases to score.
    [ValidateSet("synthetic", "real", "all")]
    [string]$Cases,
    [ValidateRange(1, 20)]
    [int]$BatchSize = 10,
    [ValidateRange(1, 365)]
    [int]$Days = 90,
    [switch]$Resume,
    [ValidateRange(0, 3650)]
    [int]$OlderThanDays = 30,
    [switch]$Apply,
    # serve / import / invoices: also open the panel to paired devices of the home network.
    [switch]$Red,
    # devices: revoke one device by name, or all of them.
    [ValidateLength(1, 40)]
    [string]$Revoke,
    [switch]$RevokeAll,
    # lan-firewall: remove the rule instead of creating it.
    [switch]$Remove
)

$ErrorActionPreference = "Stop"
# $PSScriptRoot is not available yet when parameter defaults are evaluated with -File.
# Same folder as shared.storage.data_root().
$localData = if ("$env:AGENTE_LOCAL_DATA".Trim()) { "$env:AGENTE_LOCAL_DATA".Trim() } else { Join-Path (Split-Path $PSScriptRoot -Parent) ".local" }
if (-not $DataDir) { $DataDir = Join-Path $localData "MonthlyCloseAgent" }
function Get-PanelContent {
    $request = [System.Net.HttpWebRequest]::Create("http://127.0.0.1:8766")
    $request.Proxy = $null
    $request.Timeout = 5000
    $request.ReadWriteTimeout = 5000
    $response = $request.GetResponse()
    try {
        $reader = New-Object System.IO.StreamReader($response.GetResponseStream())
        try { return $reader.ReadToEnd() } finally { $reader.Dispose() }
    } finally { $response.Dispose() }
}

function Assert-PanelOnNetwork {
    # A panel already open cannot be opened to the network: the same process must listen on both ports.
    $panel = @(Get-NetTCPConnection -State Listen -LocalPort 8766 -ErrorAction SilentlyContinue).OwningProcess
    $network = @(Get-NetTCPConnection -State Listen -LocalPort 8767 -ErrorAction SilentlyContinue).OwningProcess
    if ($panel -and -not ($network | Where-Object { $_ -in $panel })) {
        throw "El panel ya esta abierto sin red. Cierra el panel abierto o ejecuta import sin -Red."
    }
}

$lanRuleName = "agente-local paneles en la red de casa"

function Write-PublicNetworkWarning {
    # The firewall rule only applies on Private networks.
    $public = Get-NetConnectionProfile | Where-Object { $_.NetworkCategory -ne "Private" -and $_.NetworkCategory -ne "DomainAuthenticated" }
    foreach ($network in $public) {
        Write-Warning "La red '$($network.Name)' es $($network.NetworkCategory): la regla no aplica en ella. Marcala como privada solo si es la red de tu casa."
    }
}

function Test-LanFirewall {
    # Without the rule the other devices only see a timeout. Reading it needs no administrator;
    # this only warns, because another rule may already let them in.
    if (-not (Get-NetFirewallRule -DisplayName $lanRuleName -ErrorAction SilentlyContinue)) {
        Write-Warning "Falta la regla del firewall: los otros dispositivos no podran entrar. Creala una vez desde PowerShell como administrador: .\scripts\agente-local.ps1 lan-firewall"
    }
    Write-PublicNetworkWarning
}

function Write-RunLog {
    # Appends a launcher line to this run's log; Python appends its output.
    param([string]$Message)
    if ($script:logFile) {
        Add-Content -LiteralPath $script:logFile -Value "[lanzador] $Message" -Encoding UTF8
    }
}

function Write-Step {
    param([string]$Message)
    Write-Host $Message
    Write-RunLog $Message
}

function Show-Notification {
    # Windows notification for an unattended run; a failure to show it never stops the run.
    param([string]$Title, [string]$Message)
    try {
        [Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null
        $template = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent(
            [Windows.UI.Notifications.ToastTemplateType]::ToastText02
        )
        $texts = $template.GetElementsByTagName("text")
        $texts.Item(0).AppendChild($template.CreateTextNode($Title)) | Out-Null
        $texts.Item(1).AppendChild($template.CreateTextNode($Message)) | Out-Null
        $toast = [Windows.UI.Notifications.ToastNotification]::new($template)
        $appId = "{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe"
        [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($appId).Show($toast)
    } catch {
        Write-Warning "No se pudo mostrar la notificacion: $($_.Exception.Message)"
    }
}

function Start-SharedOllama {
    # Returns the process this script started, or $null when a running instance is reused.
    # OLLAMA_MODELS is left alone: Ollama uses its default store unless the user set one.
    param([string]$Endpoint)
    $uri = [Uri]$Endpoint
    $env:OLLAMA_HOST = $Endpoint
    $env:OLLAMA_NUM_PARALLEL = "1"
    $probe = New-Object System.Net.Sockets.TcpClient
    try {
        $connection = $probe.BeginConnect($uri.Host, $uri.Port, $null, $null)
        if (-not $connection.AsyncWaitHandle.WaitOne(3000)) {
            throw "El puerto de Ollama no respondio a tiempo."
        }
        try {
            $probe.EndConnect($connection)
            $running = $true
        } catch [System.Net.Sockets.SocketException] {
            if ($_.Exception.SocketErrorCode -ne [System.Net.Sockets.SocketError]::ConnectionRefused) {
                throw
            }
            $running = $false
        }
    } finally {
        $probe.Close()
    }
    if ($running) {
        Write-RunLog "Usando Ollama existente; no se cerrara al terminar."
        return $null
    }
    $ollama = Join-Path $env:LOCALAPPDATA "Programs\Ollama\ollama.exe"
    if (-not (Test-Path -LiteralPath $ollama)) {
        $found = Get-Command ollama.exe -CommandType Application -ErrorAction SilentlyContinue |
            Select-Object -First 1
        if (-not $found) { throw "No se encuentra Ollama." }
        $ollama = $found.Source
    }
    Write-Step "Iniciando Ollama compartido para facturas y cierre mensual."
    return Start-Process -FilePath $ollama -ArgumentList "serve" -NoNewWindow -PassThru
}

function Wait-OllamaModels {
    # Returns the installed models once the endpoint answers.
    param([string]$Endpoint, $Process)
    $deadline = (Get-Date).AddSeconds(30)
    while ($true) {
        if ($Process -and $Process.HasExited) { throw "Ollama termino antes de estar listo." }
        try {
            return (Invoke-RestMethod -Uri "$Endpoint/api/tags" -TimeoutSec 2).models
        } catch [System.Net.WebException] {
            if (-not $Process -or (Get-Date) -ge $deadline) {
                throw "Ollama no respondio correctamente; no se inicia el comando."
            }
            Start-Sleep -Milliseconds 500
        }
    }
}

$root = Split-Path $PSScriptRoot -Parent
if ($Red -and ($Command -notin @("serve", "import", "invoices") -or ($Command -eq "import" -and $ReadOnly))) {
    throw "-Red solo aplica a serve, invoices e import sin -ReadOnly."
}
if ($SaveCases -and ($Command -ne "import" -or $ReadOnly)) {
    throw "-SaveCases solo aplica a import sin -ReadOnly."
}
if ($Cases -and $Command -notin @("evaluate-model", "invoices-evaluate-model")) {
    throw "-Cases solo aplica a evaluate-model e invoices-evaluate-model."
}
if ($PSBoundParameters.ContainsKey("Port") -and $Command -ne "serve") {
    throw "-Port solo aplica a serve."
}
if ($Red) { Test-LanFirewall }
if ($Command -eq "lan-firewall") {
    # Inbound TCP to the two network panel ports, only on Private networks and from the
    # local subnet. Nothing listens there unless a panel runs with -Red.
    $principal = [Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
    if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        throw "Abre PowerShell como administrador para crear o quitar la regla del firewall."
    }
    Get-NetFirewallRule -DisplayName $lanRuleName -ErrorAction SilentlyContinue | Remove-NetFirewallRule
    if ($Remove) {
        Write-Host "Regla del firewall quitada: los paneles ya no son alcanzables desde la red."
        exit 0
    }
    New-NetFirewallRule -DisplayName $lanRuleName -Direction Inbound -Action Allow -Protocol TCP `
        -LocalPort 8767, 8768 -Profile Private -RemoteAddress LocalSubnet | Out-Null
    Write-Host "Regla creada: puertos 8767 (cierre) y 8768 (facturas), solo redes privadas y tu subred."
    Write-PublicNetworkWarning
    exit 0
}
function Get-OllamaSettings {
    # URL and model of the shared ollama section of configuracion.yaml; Python reads the YAML.
    $lines = @(& $python -m shared.config ollama)
    if ($LASTEXITCODE -ne 0 -or $lines.Count -ne 2) { throw "No se pudo leer la seccion ollama de configuracion.yaml." }
    return @("$($lines[0])".Trim().TrimEnd("/"), "$($lines[1])".Trim())
}
function Assert-ModelInstalled {
    # Ollama lists a model pulled without a tag as name:latest.
    param($Models, [string]$Model)
    function Get-TaggedModel([string]$Name) { if ($Name -like "*:*") { $Name } else { "${Name}:latest" } }
    $wanted = Get-TaggedModel $Model
    if (-not ($Models | Where-Object { (Get-TaggedModel $_.name) -ceq $wanted })) {
        throw "El modelo configurado no esta instalado. No se descargara automaticamente."
    }
}
$python = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $python)) {
    throw "Falta .venv. Ejecuta scripts\bootstrap.ps1."
}
# One log per execution in each feature's local data folder; Python keeps the last 10.
# "login -Mailbox facturas" signs in to the invoice mailbox; the name is reserved for it.
$invoiceLogin = $Command -eq "login" -and $Mailbox -eq "facturas"
if ($Command -like "invoices*" -or $invoiceLogin) {
    $logDir = Join-Path $localData "MailInvoiceAgent\logs"
    $logCommand = if ($invoiceLogin) { "login" } elseif ($Command -ne "invoices") { $Command.Substring(9) } elseif ($Resume) { "resume" } else { "batch" }
} else {
    $logDir = Join-Path $DataDir "logs"
    $logCommand = $Command
}
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$script:logFile = Join-Path $logDir ("{0}-{1}.log" -f (Get-Date -Format "yyyyMMdd-HHmmss"), $logCommand)
$previousEnvironment = @{}
foreach ($key in @("PYTHONPATH", "OLLAMA_HOST", "OLLAMA_NUM_PARALLEL")) {
    $previousEnvironment[$key] = [Environment]::GetEnvironmentVariable($key, "Process")
}
$ollamaProcess = $null
$exitCode = 1
Push-Location $root
try {
    $env:PYTHONPATH = Join-Path $root "src"

    if ($Command -eq "devices") {
        # Lists, or revokes, the devices paired with each panel; no Ollama, no mailbox.
        $devices = @("-u", "-m", "shared.lan_access")
        if ($RevokeAll) { $devices += "--revoke-all" } elseif ($Revoke) { $devices += @("--revoke", $Revoke) }
        & $python @devices
        exit $LASTEXITCODE
    }

    if ($invoiceLogin) {
        # Opens Microsoft's page in the system browser; the agent never sees the password.
        & $python -u -m mail_invoices.main --login --log-file $script:logFile
        exit $LASTEXITCODE
    }

    if ($Command -eq "invoices-check-config") {
        # Says what is missing, in order; no mailbox, no Ollama start, nothing written.
        & $python -u -m mail_invoices.main --check-config --log-file $script:logFile
        exit $LASTEXITCODE
    }

    if ($Command -eq "invoices-cleanup") {
        # Preview by default; -Apply backs up the database and deletes. No Ollama, no mailbox.
        $cleanup = @(
            "-u", "-m", "mail_invoices.main", "--cleanup-batches",
            "--older-than-days", "$OlderThanDays", "--log-file", $script:logFile
        )
        if ($Apply) { $cleanup += "--apply" }
        & $python @cleanup
        exit $LASTEXITCODE
    }

    if ($Command -eq "invoices-capture-cases") {
        # Reads the filed messages and the workbook into evaluation cases; no Ollama, nothing moved or written.
        & $python -u -m mail_invoices.main --capture-cases --log-file $script:logFile
        exit $LASTEXITCODE
    }

    if ($Command -eq "invoices-evaluate-model") {
        # Scores the invoice prompts with the saved cases; no mailbox, no workbook.
        $endpoint, $model = Get-OllamaSettings
        $ollamaProcess = Start-SharedOllama $endpoint
        Assert-ModelInstalled (Wait-OllamaModels $endpoint $ollamaProcess) $model
        $evaluation = @("-u", "-m", "mail_invoices.main", "--evaluate-model", "--log-file", $script:logFile)
        if ($Cases) { $evaluation += @("--cases", $Cases) }
        & $python @evaluation
        $exitCode = $LASTEXITCODE
        exit $exitCode
    }

    if ($Command -eq "invoices") {
        $endpoint = (Get-OllamaSettings)[0]
        $ollamaProcess = Start-SharedOllama $endpoint
        Wait-OllamaModels $endpoint $ollamaProcess | Out-Null
        $mode = if ($Resume) { "--resume-invoice-batch" } else { "--process-invoice-batch" }
        $batch = @(
            "-u", "-m", "mail_invoices.main", $mode,
            "--batch-size", "$BatchSize", "--days", "$Days", "--log-file", $script:logFile
        )
        if ($Red) { $batch += "--lan" }
        & $python @batch
        $exitCode = $LASTEXITCODE
        if ($exitCode -ne 0) {
            Write-Warning "El lote de facturas termino con codigo $exitCode. Revisa su informe antes de repetir: $($script:logFile)"
            Write-RunLog "El lote termino con codigo $exitCode."
        }
        exit $exitCode
    }

    $needsOllama = $Command -in @("import", "evaluate-model") -or ($Command -in @("scan", "pilot") -and -not $ReadOnly)
    if ($Command -eq "scheduled") {
        # Only a month whose close is due and not yet done reads the mailbox; skip Ollama otherwise.
        & $python -c (
            "import sys; from datetime import datetime; from pathlib import Path; " +
            "from zoneinfo import ZoneInfo; from monthly_close.main import due_close_month, open_store; " +
            "s = open_store(Path(sys.argv[1])); p = s.preferences(); " +
            "sys.exit(0 if due_close_month(datetime.now(ZoneInfo(p.timezone)), p.timezone, s.last_close()) else 3)"
        ) $DataDir
        if ($LASTEXITCODE -eq 3) {
            Write-Step "Sin cierre pendiente: el ultimo mes vencido ya esta cerrado."
            exit 0
        }
        $needsOllama = $LASTEXITCODE -eq 0
    }
    if ($Command -eq "import") {
        if ($Red) { Assert-PanelOnNetwork }
        # Its confirmation stays in the run log; a failure still reaches the terminal. Ollama is
        # started and checked below, so the gate must not require it to be running already.
        & $python -m monthly_close.main check-config --skip-ollama --data-dir $DataDir --log-file $script:logFile | Out-Null
        if ($LASTEXITCODE -ne 0) { throw "Configuracion no validada; no se inicia la importacion." }
    }
    if ($needsOllama) {
        $endpoint, $model = Get-OllamaSettings
        $ollamaProcess = Start-SharedOllama $endpoint
        Assert-ModelInstalled (Wait-OllamaModels $endpoint $ollamaProcess) $model
    }

    $pythonCommand = if ($Command -eq "import") { "scan" } else { $Command }
    $arguments = @(
        "-u", "-m", "monthly_close.main", $pythonCommand, "--data-dir", $DataDir, "--port", $Port,
        "--log-file", $script:logFile
    )
    if ($Start) { $arguments += @("--start", $Start) }
    if ($End) { $arguments += @("--end", $End) }
    if ($Month) { $arguments += @("--month", $Month) }
    if ($Owner) { $arguments += @("--owner", $Owner) }
    if ($Suffix) { $arguments += @("--suffix", $Suffix) }
    if ($Mailbox) { $arguments += @("--mailbox", $Mailbox) }
    if ($FromCategory) { $arguments += @("--from", $FromCategory) }
    if ($ToCategory) { $arguments += @("--to", $ToCategory) }
    if ($ReadOnly) { $arguments += "--read-only" }
    if ($ReprocessEmpty) { $arguments += "--reprocess-empty" }
    if ($SaveCases) { $arguments += "--save-cases" }
    if ($Cases) { $arguments += @("--cases", $Cases) }
    # With import, only the panel opens to the network, once the scan ends.
    if ($Red -and $Command -eq "serve") { $arguments += "--lan" }
    if ($Command -eq "import") {
        Write-Step "Iniciando recorrido del buzon."
    }
    & $python @arguments
    $exitCode = $LASTEXITCODE
    if ($Command -eq "scheduled" -and $exitCode -ne 0) {
        Show-Notification "Cierre mensual detenido" "Revisa el registro: $($script:logFile)"
    }

    if ($Command -eq "import" -and -not $ReadOnly) {
        $panelUrl = "http://127.0.0.1:8766"
        $panelProcess = $null
        try {
            $panel = $null
            try {
                $panel = Get-PanelContent
            } catch [System.Net.WebException] {
                if ($_.Exception.Status -ne [System.Net.WebExceptionStatus]::ConnectFailure) {
                    throw "El puerto del panel no responde correctamente."
                }
            }
            if ($null -eq $panel) {
                $panelArguments = @("-u", "-m", "monthly_close.main", "serve", "--data-dir", "`"$DataDir`"")
                if ($Red) { $panelArguments += "--lan" }
                $panelProcess = Start-Process -FilePath $python -ArgumentList $panelArguments -WorkingDirectory $root -PassThru
                $panelDeadline = (Get-Date).AddSeconds(15)
                while ($null -eq $panel) {
                    if ($panelProcess.HasExited -or (Get-Date) -ge $panelDeadline) {
                        throw "El panel no pudo iniciarse."
                    }
                    try {
                        $panel = Get-PanelContent
                    } catch [System.Net.WebException] {
                        if ($_.Exception.Status -ne [System.Net.WebExceptionStatus]::ConnectFailure) {
                            throw
                        }
                        Start-Sleep -Milliseconds 250
                    }
                }
            } elseif ($Red) {
                Assert-PanelOnNetwork  # opened by someone else during the import
            }
            if ($panel -notmatch '<title>Cierre mensual') {
                throw "El puerto 8766 esta ocupado por una pagina distinta al panel."
            }
            Start-Process -FilePath $panelUrl
            Write-Step "Panel abierto. Manten su terminal abierta para revisar los gastos."
            if ($Red) {
                # The network address and the pairing codes are printed by the panel process.
                $where = if ($panelProcess) { "ventana del panel que se acaba de abrir" } else { "terminal donde se abrio el panel" }
                Write-Step "La direccion para tus otros dispositivos y los codigos de emparejamiento aparecen en la $where."
            }
        } catch {
            if ($panelProcess -and -not $panelProcess.HasExited) {
                Stop-Process -Id $panelProcess.Id -ErrorAction Stop
            }
            Write-Warning "No se pudo abrir el panel: $($_.Exception.Message)"
            Write-RunLog "No se pudo abrir el panel: $($_.Exception.Message)"
            if ($exitCode -eq 0) { $exitCode = 1 }
        }
    }
} catch {
    Write-RunLog "Detenido: $($_.Exception.Message)"
    if ($Command -eq "scheduled") {
        Show-Notification "Cierre mensual detenido" "Revisa el registro: $($script:logFile)"
    }
    throw
} finally {
    if ($ollamaProcess -and -not $ollamaProcess.HasExited) {
        Write-Step "Cerrando la instancia de Ollama iniciada por este script."
        Stop-Process -Id $ollamaProcess.Id -ErrorAction Stop
        $ollamaProcess.WaitForExit()
    }
    foreach ($key in $previousEnvironment.Keys) {
        [Environment]::SetEnvironmentVariable($key, $previousEnvironment[$key], "Process")
    }
    Pop-Location
}
exit $exitCode
