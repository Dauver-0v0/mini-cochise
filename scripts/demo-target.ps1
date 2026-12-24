param(
    [int]$Port = 9999,
    [switch]$Stop,
    [switch]$Status,
    [switch]$NoWait
)

$ErrorActionPreference = "Stop"
$projectRoot = Split-Path -Parent $PSScriptRoot
$logDir = Join-Path $projectRoot "logs"
$pidFile = Join-Path $logDir "demo-target.pid"
$stdoutLog = Join-Path $logDir "demo-target.out.log"
$stderrLog = Join-Path $logDir "demo-target.err.log"
$scriptPath = Join-Path $PSScriptRoot "demo-target.py"

function Get-ListenerPid {
    param([int]$ListenPort)
    try {
        $conn = Get-NetTCPConnection -LocalPort $ListenPort -State Listen -ErrorAction SilentlyContinue |
            Select-Object -First 1
        if ($conn) { return [int]$conn.OwningProcess }
    } catch {
    }
    return 0
}

function Stop-DemoTarget {
    $listener = Get-ListenerPid $Port
    $saved = 0
    if (Test-Path -LiteralPath $pidFile) {
        try { $saved = [int](Get-Content -LiteralPath $pidFile -ErrorAction SilentlyContinue | Select-Object -First 1) } catch { $saved = 0 }
    }
    $stopped = $false
    foreach ($candidate in @($saved, $listener)) {
        if ($candidate -gt 0) {
            try {
                $proc = Get-Process -Id $candidate -ErrorAction Stop
                if ($candidate -eq $listener -or $proc.ProcessName -match "python") {
                    Stop-Process -Id $candidate -Force -ErrorAction SilentlyContinue
                    $stopped = $true
                }
            } catch {
            }
        }
    }
    Remove-Item -LiteralPath $pidFile -Force -ErrorAction SilentlyContinue
    if ($stopped) {
        Write-Host "[OK] Acme demo target stopped (port $Port)." -ForegroundColor Green
    } else {
        Write-Host "[INFO] Acme demo target is not running on port $Port." -ForegroundColor DarkGray
    }
}

function Show-DemoTargetStatus {
    $listener = Get-ListenerPid $Port
    $healthy = $false
    if ($listener -ne 0) {
        try {
            $health = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/healthz" -TimeoutSec 3
            $healthy = ($health.status -eq "ok")
        } catch {
            $healthy = $false
        }
    }
    if ($listener -ne 0 -and $healthy) {
        Write-Host "[OK] Acme demo target is listening on 0.0.0.0:$Port (PID $listener)." -ForegroundColor Green
        Write-Host "     host: http://127.0.0.1:$Port/   container: http://host.docker.internal:$Port/" -ForegroundColor DarkGray
        exit 0
    }
    if ($listener -ne 0) {
        Write-Host "[WARN] Port $Port is in use (PID $listener), but /healthz did not answer." -ForegroundColor Yellow
        exit 1
    }
    Write-Host "[INFO] Acme demo target is not running on port $Port." -ForegroundColor DarkGray
    exit 1
}

if ($Stop) {
    Stop-DemoTarget
    exit 0
}

if ($Status) {
    Show-DemoTargetStatus
}

$existing = Get-ListenerPid $Port
if ($existing -ne 0) {
    Write-Host "[INFO] Port $Port is already in use (PID $existing)." -ForegroundColor Yellow
    try {
        $health = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/healthz" -TimeoutSec 3
        if ($health.status -eq "ok") {
            Write-Host "[OK] Acme demo target is already running: http://127.0.0.1:$Port/" -ForegroundColor Green
            exit 0
        }
    } catch {
    }
    Write-Host "[FAIL] Port $Port is occupied by another process. Use -Port 10000 or stop the process." -ForegroundColor Red
    exit 1
}

if (-not (Test-Path -LiteralPath $scriptPath)) {
    Write-Host "[FAIL] Missing $scriptPath" -ForegroundColor Red
    exit 1
}
if (-not (Test-Path -LiteralPath $logDir)) {
    New-Item -ItemType Directory -Path $logDir | Out-Null
}

$venvPython = Join-Path $projectRoot ".venv\Scripts\python.exe"
$pythonExe = if (Test-Path -LiteralPath $venvPython) { $venvPython } else { "python" }
Write-Host "[INFO] Starting Acme demo target on 0.0.0.0:$Port ..." -ForegroundColor DarkGray
$proc = Start-Process -FilePath $pythonExe `
    -ArgumentList @($scriptPath, "--bind", "0.0.0.0", "--port", [string]$Port) `
    -WorkingDirectory $projectRoot `
    -WindowStyle Hidden `
    -RedirectStandardOutput $stdoutLog `
    -RedirectStandardError $stderrLog `
    -PassThru

$healthy = $false
if (-not $NoWait) {
    $deadline = (Get-Date).AddSeconds(20)
    while ((Get-Date) -lt $deadline) {
        Start-Sleep -Milliseconds 300
        try {
            $health = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/healthz" -TimeoutSec 2
            if ($health.status -eq "ok") { $healthy = $true; break }
        } catch {
        }
        if ($proc.HasExited) { break }
    }
} else {
    $healthy = $true
}

$listener = Get-ListenerPid $Port
if ($listener -ne 0) {
    Set-Content -LiteralPath $pidFile -Value $listener -Encoding ASCII
} elseif (-not $proc.HasExited) {
    Set-Content -LiteralPath $pidFile -Value $proc.Id -Encoding ASCII
}

if (-not $healthy) {
    Write-Host "[FAIL] Acme demo target did not become healthy on port $Port." -ForegroundColor Red
    if (Test-Path -LiteralPath $stderrLog) {
        Get-Content -LiteralPath $stderrLog -Tail 12 | ForEach-Object { Write-Host "  $_" -ForegroundColor DarkGray }
    }
    exit 1
}

Write-Host "[OK] Acme demo target is ready." -ForegroundColor Green
Write-Host "     Host      : http://127.0.0.1:$Port/" -ForegroundColor DarkGray
Write-Host "     Container : http://host.docker.internal:$Port/" -ForegroundColor DarkGray
Write-Host "     Endpoints : /  /login.html  /about.html  /robots.txt  /healthz" -ForegroundColor DarkGray
Write-Host "     Stop      : scripts\demo-target.ps1 -Stop" -ForegroundColor DarkGray
exit 0
