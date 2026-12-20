param(
    [switch]$AllowMock,
    [switch]$AllowNoTarget
)

$ErrorActionPreference = "Continue"
. (Join-Path $PSScriptRoot "common.ps1")

$projectRoot = $script:ProjectRoot
$envPath = Join-Path $projectRoot ".env"
$dotenvLoaded = Import-DotEnv $envPath
Repair-NoProxy
$failures = 0
$warnings = 0

Write-Host ""
Write-Host "Mini Cochise - S13 environment check" -ForegroundColor Cyan
Write-Host "Project: $projectRoot"
Write-Host ""

if ($dotenvLoaded) {
    Write-Host "[OK] .env loaded" -ForegroundColor Green
} else {
    Write-Host "[WARN] .env not found; copy .env.example to .env and fill live model settings" -ForegroundColor Yellow
    $warnings++
}

# Python (prefer the project interpreter managed by uv; the Windows Store
# python.exe alias by itself is not a usable interpreter).
$pythonVersion = ""
if (Test-Command "uv") {
    Push-Location $projectRoot
    try {
        $pythonVersion = Get-ExternalVersion "uv" -Arguments @("run", "python", "--version")
    } finally {
        Pop-Location
    }
}
if (-not $pythonVersion) {
    $pythonVersion = Get-ExternalVersion "python"
}
$pythonOk = $false
if ($pythonVersion) {
    if ($pythonVersion -match "Python\s+(\d+)\.(\d+)") {
        $major = [int]$Matches[1]
        $minor = [int]$Matches[2]
        if ($major -gt 3 -or ($major -eq 3 -and $minor -ge 11)) {
            $pythonOk = $true
        }
    }
}
if ($pythonOk) {
    Write-CheckResult "Python >= 3.11" $true $pythonVersion
} else {
    Write-CheckResult "Python >= 3.11" $false "install Python 3.11+ or run: uv python install"
    $failures++
}

# uv
if (Test-Command "uv") {
    $uvVersion = Get-ExternalVersion "uv"
    Write-CheckResult "uv" $true $uvVersion
} else {
    Write-CheckResult "uv" $false "install uv: https://docs.astral.sh/uv/"
    $failures++
}

# Node / npm
if (Test-Command "node") {
    $nodeVersion = Get-ExternalVersion "node"
    Write-CheckResult "Node.js" $true $nodeVersion
} else {
    Write-CheckResult "Node.js" $false "install Node.js 20+"
    $failures++
}
if (Test-Command "npm") {
    $npmVersion = Get-ExternalVersion "npm"
    Write-CheckResult "npm" $true $npmVersion
} else {
    Write-CheckResult "npm" $false "npm is missing"
    $failures++
}

# Docker
$dockerOk = $false
$dockerVersion = ""
if (Test-Command "docker") {
    try {
        $dockerOutput = & docker info --format "{{.ServerVersion}}" 2>$null
        $dockerExit = $LASTEXITCODE
        $dockerVersion = ($dockerOutput | Select-Object -First 1) -as [string]
        if ($dockerExit -eq 0 -and $dockerVersion) {
            $dockerOk = $true
        }
    } catch {
        $dockerOk = $false
    }
}
if ($dockerOk) {
    Write-CheckResult "Docker engine" $true "server $dockerVersion"
} else {
    Write-CheckResult "Docker engine" $false "start Docker Desktop and wait for the engine"
    $failures++
}

# Attacker container
$attackerName = "mini-attacker"
$attackerRunning = $false
if ($dockerOk) {
    try {
        $inspectOutput = & docker inspect -f "{{.State.Running}}" $attackerName 2>$null
        $inspectExit = $LASTEXITCODE
        $state = ($inspectOutput | Select-Object -First 1) -as [string]
        $attackerRunning = ($inspectExit -eq 0 -and $state -eq "true")
    } catch {
        $attackerRunning = $false
    }
    if ($attackerRunning) {
        Write-CheckResult "Attacker container" $true "$attackerName is running"
    } else {
        Write-CheckResult "Attacker container" $false "start it with: docker compose -f lab/attacker.compose.yml up -d"
        $failures++
    }
}

if ($attackerRunning) {
    $isolationOk = $false
    $isolationDetail = ""
    try {
        & docker exec $attackerName sh -c "if [ -e /var/run/docker.sock ]; then exit 11; fi; if [ -e /opt/mini-cochise-lab/target/proof_seed ]; then exit 12; fi" 2>$null
        $isolationCode = $LASTEXITCODE
        if ($isolationCode -eq 0) {
            $isolationOk = $true
        } elseif ($isolationCode -eq 11) {
            $isolationDetail = "Docker socket is visible inside the attacker container"
        } elseif ($isolationCode -eq 12) {
            $isolationDetail = "target proof_seed is visible inside the attacker container"
        } else {
            $isolationDetail = "isolation probe failed with exit $isolationCode"
        }
    } catch {
        $isolationDetail = "could not run the isolation probe"
    }
    if ($isolationOk) {
        Write-CheckResult "Attacker isolation" $true "no Docker socket and no proof_seed visibility"
    } else {
        Write-CheckResult "Attacker isolation" $false $isolationDetail
        $failures++
    }
} else {
    Write-CheckResult "Attacker isolation" $false "attacker container is not running"
    $failures++
}

# Target VM web port
$targetHost = Get-TargetHost
$targetPortText = Get-EnvValue "TARGET_WEB_PORT" "8080"
$targetPort = 8080
if ($targetPortText -match "^\d+$") {
    $targetPort = [int]$targetPortText
}
$targetOk = $false
if ($targetHost) {
    $targetOk = Test-TcpPort -HostName $targetHost -Port $targetPort -TimeoutMs 2500
}
if ($targetOk) {
    Write-CheckResult "Target VM web port" $true "$targetHost`:$targetPort is reachable"
} elseif ($AllowNoTarget) {
    Write-CheckResult "Target VM web port" $false "no default target; configure the target inside the agent console" $true
    $warnings++
} else {
    if (-not $targetHost) {
        Write-CheckResult "Target VM web port" $false "TARGET_VM_IP is not set and no task target was found"
    } else {
        Write-CheckResult "Target VM web port" $false "$targetHost`:$targetPort is not reachable"
    }
    Write-Host ""
    Write-Host "  Target VM is not ready." -ForegroundColor Yellow
    Write-Host "  1. Start the VMware target VM (Ubuntu with the DVWA + Audit API stack)." -ForegroundColor Yellow
    Write-Host "  2. Use Bridged networking, or NAT with a route from Docker Desktop to the VM." -ForegroundColor Yellow
    Write-Host "  3. Allow inbound TCP $targetPort on the VM firewall and confirm the stack is up." -ForegroundColor Yellow
    Write-Host "  4. Test from Windows: Test-NetConnection $targetHost -Port $targetPort" -ForegroundColor Yellow
    Write-Host "  5. On the VM: cd /opt/mini-cochise-lab; bash target/reset.sh up" -ForegroundColor Yellow
    Write-Host ""
    $failures++
}

if ($AllowNoTarget) {
    Write-CheckResult "Attacker -> target Web" $false "skipped; the target is configured inside the agent console" $true
    $warnings++
} elseif ($attackerRunning -and $targetOk) {
    $attackerTargetOk = $false
    $attackerTargetDetail = ""
    try {
        & docker exec $attackerName curl -sS -o /dev/null --max-time 5 "http://${targetHost}:${targetPort}/" 2>$null
        $attackerTargetExit = $LASTEXITCODE
        if ($attackerTargetExit -eq 0) {
            $attackerTargetOk = $true
        } else {
            $attackerTargetDetail = "curl exit $attackerTargetExit"
        }
    } catch {
        $attackerTargetDetail = "could not run curl inside the attacker container"
    }
    if ($attackerTargetOk) {
        Write-CheckResult "Attacker -> target Web" $true "$targetHost`:$targetPort is reachable from $attackerName"
    } else {
        Write-CheckResult "Attacker -> target Web" $false $attackerTargetDetail
        Write-Host "  Check VMware routing/firewall and Docker Desktop network access to the target VM." -ForegroundColor Yellow
        $failures++
    }
} else {
    Write-CheckResult "Attacker -> target Web" $false "attacker or target is unavailable"
    $failures++
}

# API / live model configuration
$api = Test-ApiConfig
if ($api.Configured) {
    Write-CheckResult "API configuration" $true "models and LITELLM_API_KEY are configured"
} else {
    $missingText = ($api.Missing -join ", ")
    if (-not $missingText) {
        $missingText = "LITELLM_API_KEY contains a placeholder value"
    }
    if ($AllowMock) {
        Write-CheckResult "API configuration" $false "missing: $missingText (mock/UI check allowed; live demo needs .env)" $true
        $warnings++
    } else {
        Write-CheckResult "API configuration" $false "missing: $missingText (fill .env before a live demo)"
        Write-Host "  Live demo requires PLANNER_MODEL, EXECUTOR_MODEL, COMPRESSOR_MODEL and LITELLM_API_KEY." -ForegroundColor Yellow
        Write-Host "  Copy .env.example to .env and fill the values from your model provider." -ForegroundColor Yellow
        $failures++
    }
}

# Frontend bundle
$distIndex = Join-Path $projectRoot "web\dist\index.html"
if (Test-Path -LiteralPath $distIndex) {
    Write-CheckResult "Frontend bundle" $true "web/dist/index.html exists"
} else {
    Write-CheckResult "Frontend bundle" $false "missing web/dist; scripts/start.ps1 will run npm run build" $true
    $warnings++
}

# Optional port info for start.ps1
$portText = Get-EnvValue "MINI_COCHISE_PORT" "8000"
$port = 8000
if ($portText -match "^\d+$") {
    $port = [int]$portText
}
$listenerPid = Get-ListenerPid $port
if ($listenerPid -ne 0) {
    Write-Host "[INFO] Port $port is currently in use (PID $listenerPid); stop the old server before scripts/start.ps1." -ForegroundColor DarkGray
}

Write-Host ""
if ($failures -eq 0) {
    if ($warnings -gt 0) {
        Write-Host "Environment check PASSED with $warnings warning(s)." -ForegroundColor Yellow
    } else {
        Write-Host "Environment check PASSED." -ForegroundColor Green
    }
    exit 0
}
Write-Host "Environment check FAILED: $failures blocking issue(s), $warnings warning(s)." -ForegroundColor Red
exit 1
