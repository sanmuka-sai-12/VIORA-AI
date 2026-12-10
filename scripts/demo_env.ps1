<#
.SYNOPSIS
    Configure process-local environment variables for the VIORA college demonstration database.
.DESCRIPTION
    Dot-source this script in PowerShell before starting uvicorn or running scripts/provision_college_demo.py:
        . .\scripts\demo_env.ps1
    To clear process-local demonstration variables cleanly afterward:
        . .\scripts\demo_env.ps1 -Clear

    Guarantees:
    - Always keeps AUTH_PROVIDER=local (process-local; does not touch .env or Supabase).
    - Never targets PostgreSQL on port 5432 or 55432, nor databases 'viora' or 'viora_test'.
    - Configures VIORA_BACKEND_URL for Vite port 5174 proxying to uvicorn port 8001 by default.
#>
[CmdletBinding()]
param(
    [switch]$Clear,
    [int]$ApiPort = 8001,
    [int]$WebPort = 5174
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

if ($Clear) {
    foreach ($name in @(
        "AUTH_PROVIDER",
        "AUTH_COOKIE_SECURE",
        "DATABASE_URL",
        "AUTH_ONBOARDING_DATABASE_URL",
        "MIGRATION_DATABASE_URL",
        "VIORA_TEST_DATABASE_URL",
        "AUTH_SIGNING_KEY",
        "CORS_ORIGINS",
        "VIORA_BACKEND_URL",
        "DEMO_API_PORT",
        "DEMO_WEB_PORT",
        "PYTHONPATH"
    )) {
        Remove-Item "Env:$name" -ErrorAction SilentlyContinue
    }
    Write-Host "Cleared process-local demonstration environment variables." -ForegroundColor Yellow
    return
}

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$DemoDbEnvPath = Join-Path $RepoRoot ".env.demo.local"

if (-not (Test-Path $DemoDbEnvPath)) {
    throw "Missing $DemoDbEnvPath. Run: python scripts/provision_college_demo.py db-up"
}

function Read-DotEnvMap([string]$Path) {
    $map = @{}
    foreach ($line in Get-Content $Path) {
        $trimmed = $line.Trim()
        if (-not $trimmed -or $trimmed.StartsWith("#")) { continue }
        $idx = $trimmed.IndexOf("=")
        if ($idx -lt 1) { continue }
        $key = $trimmed.Substring(0, $idx).Trim()
        $val = $trimmed.Substring($idx + 1).Trim()
        if (($val.StartsWith('"') -and $val.EndsWith('"')) -or ($val.StartsWith("'") -and $val.EndsWith("'"))) {
            $val = $val.Substring(1, $val.Length - 2)
        }
        $map[$key] = $val
    }
    return $map
}

$demoDbMap = Read-DotEnvMap $DemoDbEnvPath
$dbUrl = $demoDbMap["DATABASE_URL"]
$verifierUrl = $demoDbMap["AUTH_ONBOARDING_DATABASE_URL"]
$migUrl = $demoDbMap["MIGRATION_DATABASE_URL"]

if (-not $dbUrl -or -not $verifierUrl -or -not $migUrl) {
    throw "Incomplete demonstration DB configuration in $DemoDbEnvPath."
}
if ($dbUrl -notmatch "@127\.0\.0\.1:56432/viora_demo$" -or $verifierUrl -notmatch "@127\.0\.0\.1:56432/viora_demo$") {
    throw "Safety check failed: demonstration database URLs must target 127.0.0.1:56432/viora_demo."
}

$env:AUTH_PROVIDER = "local"
$env:AUTH_COOKIE_SECURE = "false"
$env:DATABASE_URL = $dbUrl
$env:AUTH_ONBOARDING_DATABASE_URL = $verifierUrl
$env:MIGRATION_DATABASE_URL = $migUrl
$env:VIORA_BACKEND_URL = "http://127.0.0.1:$ApiPort"
$env:DEMO_API_PORT = "$ApiPort"
$env:DEMO_WEB_PORT = "$WebPort"
$env:CORS_ORIGINS = "http://localhost:$WebPort,http://127.0.0.1:$WebPort"
$env:PYTHONPATH = "backend"

if ($demoDbMap.ContainsKey("AUTH_SIGNING_KEY") -and $demoDbMap["AUTH_SIGNING_KEY"]) {
    $env:AUTH_SIGNING_KEY = $demoDbMap["AUTH_SIGNING_KEY"]
} else {
    $bytes = New-Object byte[] 32
    [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    $env:AUTH_SIGNING_KEY = [Convert]::ToBase64String($bytes)
}

Write-Host "Process-local demonstration environment ready:" -ForegroundColor Green
Write-Host "  AUTH_PROVIDER      = $env:AUTH_PROVIDER (local demonstration mode)"
Write-Host "  DATABASE_URL       = 127.0.0.1:56432/viora_demo (restricted role)"
Write-Host "  VIORA_BACKEND_URL  = $env:VIORA_BACKEND_URL"
Write-Host "  CORS_ORIGINS       = $env:CORS_ORIGINS"
Write-Host "  Suggested ports    = API :$ApiPort | Web :$WebPort"
