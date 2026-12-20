param(
    [string]$TaskId = "P01",
    [ValidateSet("live", "mock")]
    [string]$Mode = "live",
    [string]$BaseUrl = "http://127.0.0.1:9167",
    [switch]$NoBrowser,
    [switch]$SkipReset,
    [switch]$SkipLiveCheck
)

$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "common.ps1")

$projectRoot = $script:ProjectRoot
$envPath = Join-Path $projectRoot ".env"
Import-DotEnv $envPath | Out-Null
Repair-NoProxy
$BaseUrl = $BaseUrl.TrimEnd("/")

Write-Host ""
Write-Host "Mini Cochise - S13 demo" -ForegroundColor Cyan
Write-Host "Task: $TaskId   Mode: $Mode   Server: $BaseUrl"

# Task must come from the formal P01-P12 manifest, never an inline/hardcoded task.
$manifestPath = Join-Path $projectRoot "tasks\manifest.json"
try {
    $manifest = Get-Content -LiteralPath $manifestPath -Raw -Encoding UTF8 | ConvertFrom-Json
    $formalIds = @($manifest | ForEach-Object {
        if ($_.id -match "^P\d+$") { [string]$_.id }
    })
} catch {
    Write-Host "[FAIL] Could not read tasks/manifest.json: $($_.Exception.Message)" -ForegroundColor Red
    exit 1
}
if ($formalIds -notcontains $TaskId) {
    Write-Host "[FAIL] $TaskId is not a formal P01-P12 task." -ForegroundColor Red
    Write-Host "       Choose one of: $($formalIds -join ', ')" -ForegroundColor Yellow
    exit 1
}

try {
    $health = Invoke-RestMethod -Uri "$BaseUrl/api/health" -TimeoutSec 5
} catch {
    Write-Host "[FAIL] Backend is not reachable at $BaseUrl." -ForegroundColor Red
    Write-Host "       Start it first: powershell -ExecutionPolicy Bypass -File scripts/start.ps1" -ForegroundColor Yellow
    exit 1
}
if ($health.status -ne "ok") {
    Write-Host "[FAIL] Backend health check did not return ok." -ForegroundColor Red
    exit 1
}

$settings = $null
try {
    $settings = Invoke-RestMethod -Uri "$BaseUrl/api/settings" -TimeoutSec 10
} catch {
    Write-Host "[FAIL] Could not read API settings from $BaseUrl." -ForegroundColor Red
    exit 1
}

if ($Mode -eq "live" -and -not $SkipLiveCheck) {
    if (-not $settings.live_configured) {
        Write-Host "[FAIL] Live model configuration is not active in the running server." -ForegroundColor Red
        Write-Host "       Fill .env (PLANNER_MODEL, EXECUTOR_MODEL, COMPRESSOR_MODEL, LITELLM_API_KEY)" -ForegroundColor Yellow
        Write-Host "       then restart the server with scripts/start.ps1." -ForegroundColor Yellow
        Write-Host "       A live demo must not be replaced with a mock or pre-recorded session." -ForegroundColor Yellow
        exit 1
    }
    Write-Host "[OK] Live planner/executor configuration is active" -ForegroundColor Green
} elseif ($Mode -eq "mock") {
    Write-Host "[WARN] Mock mode is for UI smoke testing only; it is not a live demo." -ForegroundColor Yellow
}

if (-not $SkipReset) {
    Write-Host "[INFO] Resetting target VM lab and attacker container..." -ForegroundColor DarkGray
    try {
        $reset = Invoke-RestMethod -Method Post -Uri "$BaseUrl/api/lab/reset" -TimeoutSec 600
    } catch {
        $detail = $_.ErrorDetails.Message
        if (-not $detail) {
            $detail = $_.Exception.Message
        }
        Write-Host "[FAIL] Lab reset failed: $detail" -ForegroundColor Red
        Write-Host "       Check TARGET_VM_SSH_HOST/TARGET_VM_SSH_USER/TARGET_VM_SSH_KEY in .env and the VM." -ForegroundColor Yellow
        Write-Host "       For a UI-only smoke test, use -SkipReset (not for the live demo)." -ForegroundColor Yellow
        exit 1
    }
    Write-Host ("[OK] Lab reset complete: {0}:{1} healthy={2}" -f $reset.target_host, $reset.web_port, $reset.web_healthy) -ForegroundColor Green
} else {
    Write-Host "[WARN] Target VM reset was skipped with -SkipReset." -ForegroundColor Yellow
}

$payload = @{ task_id = $TaskId; mode = $Mode } | ConvertTo-Json
try {
    $session = Invoke-RestMethod -Method Post -Uri "$BaseUrl/api/sessions" `
        -ContentType "application/json" -Body $payload -TimeoutSec 30
} catch {
    $detail = $_.ErrorDetails.Message
    if (-not $detail) {
        $detail = $_.Exception.Message
    }
    Write-Host "[FAIL] Could not create the demo session: $detail" -ForegroundColor Red
    exit 1
}

$sessionUrl = "$BaseUrl/session/$($session.id)"
Write-Host ""
Write-Host "Demo session started." -ForegroundColor Green
Write-Host "  Task     : $TaskId ($($session.task_title))"
Write-Host "  Mode     : $Mode"
Write-Host "  Session  : $($session.id)"
Write-Host "  Status   : $($session.status)"
Write-Host "  URL      : $sessionUrl"
Write-Host ""
Write-Host "Open this URL in the single-port UI. The session runs asynchronously." -ForegroundColor DarkGray
Write-Host "Backup trace for fallback: logs/demo_backup.jsonl" -ForegroundColor DarkGray

if (-not $NoBrowser) {
    Start-Process $sessionUrl
}
exit 0
