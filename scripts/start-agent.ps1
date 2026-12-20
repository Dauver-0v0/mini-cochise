param(
    [int]$Port = 8000,
    [switch]$NoBrowser,
    [switch]$SkipBuild,
    [switch]$RequireLive
)

$params = @{
    Port = $Port
    AllowNoTarget = $true
}
if ($NoBrowser) { $params["NoBrowser"] = $true }
if ($SkipBuild) { $params["SkipBuild"] = $true }
if ($RequireLive) { $params["RequireLive"] = $true }
& (Join-Path $PSScriptRoot "start.ps1") @params
exit $LASTEXITCODE
