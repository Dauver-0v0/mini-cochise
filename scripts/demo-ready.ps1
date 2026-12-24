param(
    [int]$Port = 0,
    [switch]$RestartBackend,
    [switch]$ResetLab,
    [switch]$Build,
    [string]$SessionId = ""
)

# One-command demo preflight and recovery. ASCII-only for Windows PowerShell 5.1.
$ErrorActionPreference = "Continue"
. (Join-Path $PSScriptRoot "common.ps1")

$projectRoot = $script:ProjectRoot
$dotenvLoaded = Import-DotEnv (Join-Path $projectRoot ".env")
Repair-NoProxy
$failures = 0

function Write-Step([string]$Message) {
    Write-Host ""
    Write-Host "== $Message ==" -ForegroundColor Cyan
}

function Get-MiniHealth([int]$TestPort) {
    try {
        $health = Invoke-RestMethod -Uri ("http://127.0.0.1:{0}/api/health" -f $TestPort) -TimeoutSec 2
        if ($health.status -eq "ok" -and $health.service -eq "mini-cochise-api") {
            return $true
        }
    } catch {
    }
    return $false
}

function Test-LocalBind([int]$TestPort) {
    $listener = $null
    try {
        $listener = New-Object System.Net.Sockets.TcpListener([System.Net.IPAddress]::Loopback, $TestPort)
        $listener.Start()
        return $true
    } catch {
        return $false
    } finally {
        if ($listener) {
            try { $listener.Stop() } catch {}
        }
    }
}

function Resolve-DockerDesktopPath {
    $candidates = @(
        "D:\SOF\Docker\Docker Desktop.exe",
        "C:\Program Files\Docker\Docker\Docker Desktop.exe"
    )
    $shortcut = Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs\Docker Desktop.lnk"
    if (Test-Path -LiteralPath $shortcut) {
        try {
            $shell = New-Object -ComObject WScript.Shell
            $target = $shell.CreateShortcut($shortcut).TargetPath
            if ($target) { $candidates += $target }
        } catch {
        }
    }
    foreach ($candidate in $candidates) {
        if ($candidate -and (Test-Path -LiteralPath $candidate)) {
            return $candidate
        }
    }
    return ""
}

Write-Host ""
Write-Host "Mini Cochise - demo-ready preflight" -ForegroundColor Cyan
if ($dotenvLoaded) {
    Write-CheckResult ".env loaded" $true
} else {
    Write-CheckResult ".env loaded" $false "copy .env.example to .env"
    $failures++
}

# 1. Docker engine (start Docker Desktop when needed).
Write-Step "Docker engine"
& docker info --format "{{.ServerVersion}}" *> $null
if ($LASTEXITCODE -ne 0) {
    $desktop = Resolve-DockerDesktopPath
    if ($desktop) {
        Write-Host "[INFO] Starting Docker Desktop: $desktop" -ForegroundColor DarkGray
        Start-Process -FilePath $desktop | Out-Null
        $deadline = (Get-Date).AddSeconds(150)
        while ((Get-Date) -lt $deadline) {
            Start-Sleep -Seconds 2
            & docker info --format "{{.ServerVersion}}" *> $null
            if ($LASTEXITCODE -eq 0) { break }
        }
    }
}
& docker info --format "{{.ServerVersion}}" *> $null
if ($LASTEXITCODE -eq 0) {
    Write-CheckResult "Docker engine" $true
} else {
    Write-CheckResult "Docker engine" $false "start Docker Desktop and retry"
    $failures++
}

# 2. Local attacker container.
Write-Step "Attacker container"
& docker exec mini-attacker sh -lc "true" *> $null
if ($LASTEXITCODE -ne 0) {
    & docker start mini-attacker *> $null
    Start-Sleep -Seconds 2
}
& docker exec mini-attacker sh -lc "true" *> $null
if ($LASTEXITCODE -eq 0) {
    Write-CheckResult "mini-attacker" $true
} else {
    $compose = Join-Path $projectRoot "lab\attacker.compose.yml"
    Write-Host "[INFO] Recreating mini-attacker from lab\attacker.compose.yml" -ForegroundColor DarkGray
    & docker compose -f $compose up -d
    Start-Sleep -Seconds 3
    & docker exec mini-attacker sh -lc "true" *> $null
    if ($LASTEXITCODE -eq 0) {
        Write-CheckResult "mini-attacker" $true
    } else {
        Write-CheckResult "mini-attacker" $false "docker compose -f lab\attacker.compose.yml up -d"
        $failures++
    }
}

# 3. Target VM and experiment containers.
Write-Step "Target VM"
$targetHost = Get-EnvValue "TARGET_VM_IP" (Get-TargetHost)
$sshHost = Get-EnvValue "TARGET_VM_SSH_HOST" $targetHost
$sshUser = Get-EnvValue "TARGET_VM_SSH_USER" "target"
$sshKey = Get-EnvValue "TARGET_VM_SSH_KEY" ""
$labDir = Get-EnvValue "TARGET_VM_LAB_DIR" "/opt/mini-cochise-lab"
if ($targetHost -and (Test-TcpPort $targetHost 22 2500)) {
    Write-CheckResult "Target VM reachable ($targetHost)" $true
    if ($sshKey -and (Test-Path -LiteralPath $sshKey)) {
        if ($ResetLab) {
            $remote = "cd '$labDir' && bash target/reset.sh reset"
        } else {
            $remote = "cd '$labDir' && docker compose -f target.compose.yml up -d"
        }
        $remoteOutput = & ssh.exe -i $sshKey -o BatchMode=yes -o ConnectTimeout=8 "$sshUser@$sshHost" $remote 2>&1
        if ($LASTEXITCODE -eq 0) {
            Write-CheckResult "Target compose services" $true
        } else {
            Write-CheckResult "Target compose services" $false (($remoteOutput | Select-Object -Last 1) -as [string])
            $failures++
        }
        # Standalone CVE/redis containers are outside target.compose.yml.
        $extra = "docker start cve-2021-41773-apache-1 4-unacc-redis-1 2>/dev/null || true; docker ps --format '{{.Names}} {{.Status}}'"
        $extraOutput = & ssh.exe -i $sshKey -o BatchMode=yes -o ConnectTimeout=8 "$sshUser@$sshHost" $extra 2>&1
        if ($LASTEXITCODE -eq 0) {
            Write-Host "[INFO] Target containers: $((($extraOutput | Where-Object { $_ -match '^[\w.-]+ ' }) -join '; '))" -ForegroundColor DarkGray
        }
    } else {
        Write-CheckResult "SSH key" $false "TARGET_VM_SSH_KEY in .env"
        $failures++
    }
} else {
    Write-CheckResult "Target VM reachable ($targetHost)" $false "start the target VM / restore VMnet8"
    $failures++
}

# 4. Target HTTP endpoints.
Write-Step "Target services"
$code8081 = ""
$code8080 = ""
if (Test-TcpPort $targetHost 8081 2500) {
    $code8081 = (& curl.exe -sS -o NUL -w "%{http_code}" --max-time 5 ("http://{0}:8081/" -f $targetHost) 2>$null)
}
if (Test-TcpPort $targetHost 8080 2500) {
    $code8080 = (& curl.exe -sS -o NUL -w "%{http_code}" --max-time 5 ("http://{0}:8080/" -f $targetHost) 2>$null)
}
if ($code8081 -eq "200") {
    Write-CheckResult "Target 8081 (CVE-2021-41773)" $true "HTTP $code8081"
} else {
    Write-CheckResult "Target 8081 (CVE-2021-41773)" $false "HTTP '$code8081'"
    $failures++
}
if ($code8080 -match "^[23]") {
    Write-CheckResult "Target 8080 (DVWA)" $true "HTTP $code8080"
} else {
    Write-CheckResult "Target 8080 (DVWA)" $false "HTTP '$code8080'"
    $failures++
}

# 5. Web backend: reuse a healthy Mini Cochise instance, else find/use a free port.
Write-Step "Web backend"
$backendPort = 0
if ($Port -gt 0) {
    $backendPort = $Port
    if ($RestartBackend -or ((Get-ListenerPid $Port) -ne 0 -and -not (Get-MiniHealth $Port))) {
        $procs = Get-CimInstance Win32_Process | Where-Object {
            $_.CommandLine -match "mini_cochise\.cli serve .*--port\s+$Port" -and $_.Name -match "python"
        }
        foreach ($proc in $procs) { Stop-Process -Id $proc.ProcessId -Force -ErrorAction SilentlyContinue }
        Start-Sleep -Seconds 1
    }
} else {
    $candidates = @(9167) + (9170..9180)
    foreach ($candidate in $candidates) {
        if (Get-MiniHealth $candidate) {
            $backendPort = $candidate
            break
        }
    }
    if ($backendPort -eq 0) {
        foreach ($candidate in $candidates) {
            # A port can be unavailable even without a LISTEN socket (for
            # example VMware's established loopback socket on 9167), so probe
            # an actual bind before selecting it.
            if ((Get-ListenerPid $candidate) -eq 0 -and (Test-LocalBind $candidate)) {
                $backendPort = $candidate
                break
            }
        }
    }
}

if ($backendPort -eq 0) {
    Write-CheckResult "Free backend port" $false "pass -Port <free-port>"
    $failures++
} elseif (-not (Get-MiniHealth $backendPort)) {
    $listener = Get-ListenerPid $backendPort
    if ($listener -ne 0 -or -not (Test-LocalBind $backendPort)) {
        Write-CheckResult "Backend port $backendPort" $false "occupied or reserved by another process"
        $failures++
    } else {
        $distIndex = Join-Path $projectRoot "web\dist\index.html"
        if ($Build -or -not (Test-Path -LiteralPath $distIndex)) {
            Write-Host "[INFO] Building frontend..." -ForegroundColor DarkGray
            Push-Location (Join-Path $projectRoot "web")
            try {
                & npm run build
                if ($LASTEXITCODE -ne 0) {
                    Write-CheckResult "Frontend build" $false "npm run build failed"
                    $failures++
                }
            } finally {
                Pop-Location
            }
        }
        $pythonExe = Join-Path $projectRoot ".venv\Scripts\python.exe"
        if (-not (Test-Path -LiteralPath $pythonExe)) {
            Write-CheckResult "Python venv" $false "run uv sync"
            $failures++
        } else {
            $env:MINI_COCHISE_PER_SESSION_RUNTIME = "1"
            $logDir = Join-Path $projectRoot "logs"
            if (-not (Test-Path -LiteralPath $logDir)) { New-Item -ItemType Directory -Path $logDir | Out-Null }
            $stdoutLog = Join-Path $logDir "server.out.log"
            $stderrLog = Join-Path $logDir "server.err.log"
            $arguments = @("-m", "mini_cochise.cli", "serve", "--host", "127.0.0.1", "--port", [string]$backendPort)
            $process = Start-Process -FilePath $pythonExe -ArgumentList $arguments -WorkingDirectory $projectRoot -WindowStyle Hidden -RedirectStandardOutput $stdoutLog -RedirectStandardError $stderrLog -PassThru
            $healthy = $false
            $deadline = (Get-Date).AddSeconds(45)
            while ((Get-Date) -lt $deadline) {
                Start-Sleep -Milliseconds 500
                if (Get-MiniHealth $backendPort) { $healthy = $true; break }
            }
            if ($healthy) {
                $listenerPid = Get-ListenerPid $backendPort
                if ($listenerPid -eq 0) { $listenerPid = $process.Id }
                Set-Content -LiteralPath (Join-Path $logDir "server.pid") -Value $listenerPid -Encoding ASCII
            } else {
                Write-Host "[FAIL] Backend did not become healthy; see $stderrLog" -ForegroundColor Red
                $failures++
            }
        }
    }
}
if (Get-MiniHealth $backendPort) {
    Write-CheckResult "Web backend" $true ("http://127.0.0.1:{0}/" -f $backendPort)
    try {
        $settings = Invoke-RestMethod -Uri ("http://127.0.0.1:{0}/api/settings" -f $backendPort) -TimeoutSec 5
        if ($settings.live_configured -and $settings.api_key_configured) {
            Write-CheckResult "Live model configuration" $true
        } else {
            Write-CheckResult "Live model configuration" $false "configure a provider / API key in Settings"
            $failures++
        }
    } catch {
        Write-CheckResult "Live model configuration" $false "settings API unavailable"
        $failures++
    }
    if ($SessionId) {
        try {
            $session = Invoke-RestMethod -Uri ("http://127.0.0.1:{0}/api/sessions/{1}" -f $backendPort, $SessionId) -TimeoutSec 5
            $report = Invoke-RestMethod -Uri ("http://127.0.0.1:{0}/api/sessions/{1}/report" -f $backendPort, $SessionId) -TimeoutSec 8
            if ($session.id -and $report.markdown) {
                Write-CheckResult "Showcase session/report ($SessionId)" $true ("success={0}; stop_reason={1}" -f $session.success, $session.stop_reason)
            } else {
                Write-CheckResult "Showcase session/report ($SessionId)" $false "report empty"
                $failures++
            }
        } catch {
            Write-CheckResult "Showcase session/report ($SessionId)" $false "not found"
            $failures++
        }
    }
} else {
    Write-CheckResult "Web backend" $false "not healthy"
    if ($failures -eq 0) { $failures++ }
}

Write-Host ""
if ($failures -eq 0) {
    Write-Host "DEMO ENVIRONMENT READY" -ForegroundColor Green
    Write-Host ("  Web UI / API : http://127.0.0.1:{0}/" -f $backendPort)
    if ($SessionId) {
        Write-Host ("  Report       : http://127.0.0.1:{0}/sessions/{1}/report" -f $backendPort, $SessionId)
    }
    exit 0
}
Write-Host ("DEMO PREFLIGHT FAILED ({0} issue(s))" -f $failures) -ForegroundColor Red
exit 1
