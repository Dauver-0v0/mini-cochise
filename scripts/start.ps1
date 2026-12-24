param(
    [int]$Port = 9167,
    [switch]$NoBrowser,
    [switch]$SkipBuild,
    [switch]$RequireLive,
    [switch]$AllowNoTarget
)

$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "common.ps1")

$projectRoot = $script:ProjectRoot
$envPath = Join-Path $projectRoot ".env"
$dotenvLoaded = Import-DotEnv $envPath
Repair-NoProxy
$env:MINI_COCHISE_PORT = [string]$Port
if (-not $env:MINI_COCHISE_PER_SESSION_RUNTIME) {
    $env:MINI_COCHISE_PER_SESSION_RUNTIME = "1"
}

Write-Host ""
Write-Host "Mini Cochise - S13 start" -ForegroundColor Cyan
if ($dotenvLoaded) {
    Write-Host "[OK] .env loaded" -ForegroundColor Green
} else {
    Write-Host "[WARN] .env not found; live model and target reset settings may be missing" -ForegroundColor Yellow
}

# Docker must be usable before we try to start the attacker container.
try {
    $dockerProbe = & docker info --format "{{.ServerVersion}}" 2>$null
    $dockerProbeExit = $LASTEXITCODE
    if ($dockerProbeExit -ne 0) {
        throw "docker info failed"
    }
} catch {
    Write-Host "[FAIL] Docker engine is not available. Start Docker Desktop and retry." -ForegroundColor Red
    exit 1
}

# Start the attacker container when it is not already running.
$attackerName = "mini-attacker"
$attackerRunning = $false
try {
    $inspectOutput = & docker inspect -f "{{.State.Running}}" $attackerName 2>$null
    $inspectExit = $LASTEXITCODE
    $state = ($inspectOutput | Select-Object -First 1) -as [string]
    $attackerRunning = ($inspectExit -eq 0 -and $state -eq "true")
} catch {
    $attackerRunning = $false
}
if (-not $attackerRunning) {
    Write-Host "[INFO] Starting attacker container..." -ForegroundColor DarkGray
    $composeFile = Join-Path $projectRoot "lab\attacker.compose.yml"
    Push-Location $projectRoot
    try {
        & docker compose -f $composeFile up -d --build
        if ($LASTEXITCODE -ne 0) {
            Write-Host "[FAIL] Could not start the attacker container." -ForegroundColor Red
            exit 1
        }
    } finally {
        Pop-Location
    }
} else {
    # 0.6.3: containerised MCP stdio servers need Node/npm inside the attacker
    # image. Rebuild an older running container once when those are missing.
    & docker exec $attackerName sh -c "command -v node >/dev/null 2>&1" *> $null
    if ($LASTEXITCODE -ne 0) {
        Write-Host "[INFO] Rebuilding attacker container for MCP runtime dependencies..." -ForegroundColor DarkGray
        $composeFile = Join-Path $projectRoot "lab\attacker.compose.yml"
        Push-Location $projectRoot
        try {
            & docker compose -f $composeFile up -d --build
            if ($LASTEXITCODE -ne 0) {
                Write-Host "[FAIL] Could not rebuild the attacker container." -ForegroundColor Red
                exit 1
            }
        } finally {
            Pop-Location
        }
    }
}

# Build the per-session egress proxy image on first use. The proxy enforces
# that live session containers can only reach the authorised target/scope.
$proxyImage = "mini-cochise-egress-proxy:local"
& docker image inspect $proxyImage *> $null
if ($LASTEXITCODE -ne 0) {
    $proxyDir = Join-Path $projectRoot "lab\egress_proxy"
    if (Test-Path -LiteralPath $proxyDir) {
        Write-Host "[INFO] Building session egress proxy image..." -ForegroundColor DarkGray
        & docker build -t $proxyImage $proxyDir | Out-Null
        if ($LASTEXITCODE -ne 0) {
            Write-Host "[WARN] Could not build $proxyImage; isolated live sessions will fail until it is built." -ForegroundColor Yellow
        }
    } else {
        Write-Host "[WARN] lab\egress_proxy is missing; isolated live sessions will fail until it is built." -ForegroundColor Yellow
    }
}

# A fresh release does not ship .venv. Prepare it before check_env runs
# `uv run python --version`, otherwise an offline machine with a warm uv
# cache could fail the Python check before the sync step below is reached.
$venvPython = Join-Path $projectRoot ".venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $venvPython)) {
    Write-Host "[INFO] Preparing Python environment with uv sync..." -ForegroundColor DarkGray
    Push-Location $projectRoot
    $previousErrorAction = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $null = & uv sync --offline 2>&1
        $syncExit = $LASTEXITCODE
        if ($syncExit -ne 0) {
            & uv sync
            $syncExit = $LASTEXITCODE
        }
    } catch {
        $syncExit = 1
    } finally {
        $ErrorActionPreference = $previousErrorAction
        Pop-Location
    }
    if ($syncExit -ne 0) {
        Write-Host "[FAIL] uv sync failed." -ForegroundColor Red
        exit 1
    }
}

# Run the same environment checks used by the operator. Mock/UI startup is
# allowed by default; pass -RequireLive for a live demo.
$checkScript = Join-Path $PSScriptRoot "check_env.ps1"
if ($RequireLive -and $AllowNoTarget) {
    & $checkScript -AllowNoTarget
} elseif ($RequireLive) {
    & $checkScript
} elseif ($AllowNoTarget) {
    & $checkScript -AllowMock -AllowNoTarget
} else {
    & $checkScript -AllowMock
}
if ($LASTEXITCODE -ne 0) {
    Write-Host "[FAIL] Environment check failed; server was not started." -ForegroundColor Red
    exit 1
}

# Build the single-page frontend served by FastAPI.
if (-not $SkipBuild) {
    $webDir = Join-Path $projectRoot "web"
    if (-not (Test-Path -LiteralPath (Join-Path $webDir "node_modules"))) {
        Write-Host "[INFO] Installing frontend dependencies..." -ForegroundColor DarkGray
        Push-Location $webDir
        try {
            if (Test-Path -LiteralPath (Join-Path $webDir "package-lock.json")) {
                & npm ci
            } else {
                & npm install
            }
            if ($LASTEXITCODE -ne 0) {
                Write-Host "[FAIL] Frontend dependency install failed." -ForegroundColor Red
                exit 1
            }
        } finally {
            Pop-Location
        }
    }
    Write-Host "[INFO] Building frontend..." -ForegroundColor DarkGray
    Push-Location $webDir
    try {
        & npm run build
        if ($LASTEXITCODE -ne 0) {
            Write-Host "[FAIL] Frontend build failed." -ForegroundColor Red
            exit 1
        }
    } finally {
        Pop-Location
    }
}

$existingPid = Get-ListenerPid $Port
if ($existingPid -ne 0) {
    Write-Host "[FAIL] Port $Port is already in use (PID $existingPid)." -ForegroundColor Red
    Write-Host "       Stop that process first, or use: scripts/start.ps1 -Port 9177" -ForegroundColor Yellow
    exit 1
}

$logDir = Join-Path $projectRoot "logs"
if (-not (Test-Path -LiteralPath $logDir)) {
    New-Item -ItemType Directory -Path $logDir | Out-Null
}
$stdoutLog = Join-Path $logDir "server.out.log"
$stderrLog = Join-Path $logDir "server.err.log"
$pythonExe = Join-Path $projectRoot ".venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $pythonExe)) {
    Write-Host "[INFO] Preparing Python environment with uv sync..." -ForegroundColor DarkGray
    Push-Location $projectRoot
    try {
        & uv sync
        if ($LASTEXITCODE -ne 0) {
            Write-Host "[FAIL] uv sync failed." -ForegroundColor Red
            exit 1
        }
    } finally {
        Pop-Location
    }
}
$arguments = @(
    "-m", "mini_cochise.cli", "serve",
    "--host", "127.0.0.1", "--port", [string]$Port
)

Write-Host "[INFO] Starting FastAPI (API + static frontend) on 127.0.0.1:$Port..." -ForegroundColor DarkGray
$process = Start-Process -FilePath $pythonExe `
    -ArgumentList $arguments `
    -WorkingDirectory $projectRoot `
    -WindowStyle Hidden `
    -RedirectStandardOutput $stdoutLog `
    -RedirectStandardError $stderrLog `
    -PassThru

$healthUrl = "http://127.0.0.1:$Port/api/health"
$rootUrl = "http://127.0.0.1:$Port/"
$healthy = Wait-HttpOk -Url $healthUrl -TimeoutSeconds 45
$frontendReady = $healthy
if ($healthy) {
    $frontendReady = Wait-HttpOk -Url $rootUrl -TimeoutSeconds 15
}
if (-not $healthy -or -not $frontendReady) {
    Write-Host "[FAIL] Server did not become ready on $rootUrl" -ForegroundColor Red
    if (Test-Path -LiteralPath $stderrLog) {
        Get-Content -LiteralPath $stderrLog -Tail 20 | ForEach-Object {
            Write-Host "  $_" -ForegroundColor DarkGray
        }
    }
    if (-not $process.HasExited) {
        Stop-Process -Id $process.Id -Force -ErrorAction SilentlyContinue
    }
    exit 1
}

$listenerPid = Get-ListenerPid $Port
if ($listenerPid -eq 0) {
    $listenerPid = $process.Id
}
Set-Content -LiteralPath (Join-Path $logDir "server.pid") -Value $listenerPid -Encoding ASCII
Write-Host ""
Write-Host "Mini Cochise is running:" -ForegroundColor Green
Write-Host "  UI + API : $rootUrl"
Write-Host "  API      : ${rootUrl}api/"
Write-Host "  PID      : $listenerPid"
Write-Host "  stdout   : $stdoutLog"
Write-Host "  stderr   : $stderrLog"
Write-Host ""
Write-Host "Stop it with: Stop-Process -Id $listenerPid" -ForegroundColor DarkGray

if (-not $NoBrowser) {
    Start-Process $rootUrl
}
exit 0
