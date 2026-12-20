# Shared helpers for the S13 startup and demo scripts.
# Keep this file ASCII so Windows PowerShell 5.1 reads it without BOM issues.

$script:ProjectRoot = Split-Path -Parent $PSScriptRoot

function Write-CheckResult {
    param(
        [string]$Name,
        [bool]$Ok,
        [string]$Detail = "",
        [bool]$WarnOnly = $false
    )
    if ($Ok) {
        $label = "OK"
        $color = "Green"
    } elseif ($WarnOnly) {
        $label = "WARN"
        $color = "Yellow"
    } else {
        $label = "FAIL"
        $color = "Red"
    }
    $suffix = if ($Detail) { " - $Detail" } else { "" }
    Write-Host ("[{0}] {1}{2}" -f $label, $Name, $suffix) -ForegroundColor $color
}

function Import-DotEnv {
    param([string]$Path)
    if (-not (Test-Path -LiteralPath $Path)) {
        return $false
    }
    foreach ($rawLine in Get-Content -LiteralPath $Path -Encoding UTF8) {
        $line = $rawLine.Trim()
        if (-not $line -or $line.StartsWith("#")) {
            continue
        }
        if ($line.StartsWith("export ")) {
            $line = $line.Substring(7).Trim()
        }
        $index = $line.IndexOf("=")
        if ($index -le 0) {
            continue
        }
        $name = $line.Substring(0, $index).Trim()
        if ($name -notmatch "^[A-Za-z_][A-Za-z0-9_]*$") {
            continue
        }
        $value = $line.Substring($index + 1).Trim()
        if (($value.StartsWith('"') -and $value.EndsWith('"')) -or
            ($value.StartsWith("'") -and $value.EndsWith("'"))) {
            if ($value.Length -ge 2) {
                $value = $value.Substring(1, $value.Length - 2)
            }
        }
        if ([string]::IsNullOrEmpty([Environment]::GetEnvironmentVariable($name, "Process"))) {
            [Environment]::SetEnvironmentVariable($name, $value, "Process")
        }
    }
    return $true
}

function Get-EnvValue {
    param(
        [string]$Name,
        [string]$Default = ""
    )
    $value = [Environment]::GetEnvironmentVariable($Name, "Process")
    if ([string]::IsNullOrWhiteSpace($value)) {
        return $Default
    }
    return $value.Trim()
}

function Repair-NoProxy {
    # Some host environments contain bracketed IPv6 entries such as
    # "[::1]" that httpx/OpenAI clients reject as an invalid port.
    foreach ($name in @("NO_PROXY", "no_proxy")) {
        $value = [Environment]::GetEnvironmentVariable($name, "Process")
        if ([string]::IsNullOrWhiteSpace($value)) {
            continue
        }
        $clean = @()
        foreach ($part in ($value -split ",")) {
            $item = $part.Trim()
            if (-not $item) {
                continue
            }
            if ($item.Contains("[") -or $item.Contains("]")) {
                continue
            }
            $clean += $item
        }
        [Environment]::SetEnvironmentVariable($name, ($clean -join ","), "Process")
    }
}

function Get-TargetHost {
    $value = Get-EnvValue "TARGET_VM_IP" ""
    if ($value) {
        return $value
    }
    $manifest = Join-Path $script:ProjectRoot "tasks\manifest.json"
    try {
        $tasks = Get-Content -LiteralPath $manifest -Raw -Encoding UTF8 | ConvertFrom-Json
        foreach ($task in $tasks) {
            if ($task.target -and $task.target.host) {
                return [string]$task.target.host
            }
        }
    } catch {
        return ""
    }
    return ""
}

function Test-TcpPort {
    param(
        [string]$HostName,
        [int]$Port,
        [int]$TimeoutMs = 2000
    )
    if (-not $HostName -or $Port -le 0) {
        return $false
    }
    $client = New-Object System.Net.Sockets.TcpClient
    try {
        $async = $client.BeginConnect($HostName, $Port, $null, $null)
        if (-not $async.AsyncWaitHandle.WaitOne($TimeoutMs)) {
            return $false
        }
        $client.EndConnect($async)
        return $true
    } catch {
        return $false
    } finally {
        $client.Close()
    }
}

function Test-Command {
    param([string]$Name)
    return [bool](Get-Command $Name -ErrorAction SilentlyContinue)
}

function Get-ExternalVersion {
    param(
        [string]$Name,
        [string[]]$Arguments = @("--version")
    )
    try {
        $output = & $Name @Arguments 2>&1
        if ($LASTEXITCODE -ne 0) {
            return $null
        }
        return (($output | Select-Object -First 1) -as [string])
    } catch {
        return $null
    }
}

function Test-ApiConfig {
    $models = @("PLANNER_MODEL", "EXECUTOR_MODEL", "COMPRESSOR_MODEL")
    $missing = @()
    foreach ($model in $models) {
        if (-not (Get-EnvValue $model "")) {
            $missing += $model
        }
    }
    $key = Get-EnvValue "LITELLM_API_KEY" ""
    $placeholder = $false
    if ($key) {
        $lower = $key.ToLowerInvariant()
        $placeholder = ($lower -eq "your-key") -or
            ($lower -like "*replace*") -or
            ($lower -like "*changeme*") -or
            ($lower -like "*your-key*")
    }
    if (-not $key) {
        $missing += "LITELLM_API_KEY"
    }
    $configured = ($missing.Count -eq 0) -and (-not $placeholder)
    return [pscustomobject]@{
        Configured = $configured
        Missing = $missing
        PlaceholderKey = $placeholder
    }
}

function Get-ListenerPid {
    param([int]$Port)
    try {
        $connection = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue |
            Select-Object -First 1
        if ($connection) {
            return [int]$connection.OwningProcess
        }
    } catch {
        return 0
    }
    return 0
}

function Wait-HttpOk {
    param(
        [string]$Url,
        [int]$TimeoutSeconds = 30
    )
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    while ((Get-Date) -lt $deadline) {
        try {
            $response = Invoke-WebRequest -UseBasicParsing -Uri $Url -TimeoutSec 2
            if ($response.StatusCode -eq 200) {
                return $true
            }
        } catch {
            # Keep waiting for startup.
        }
        Start-Sleep -Milliseconds 500
    }
    return $false
}
