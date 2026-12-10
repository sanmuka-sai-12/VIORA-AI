<#
.SYNOPSIS
    Configure process-local environment variables for AUTH-3B.2 hosted Supabase verification.
.DESCRIPTION
    Dot-source this script in PowerShell before starting uvicorn or running hosted checks:
        . .\scripts\hosted_onboarding_env.ps1
    To clear process-local hosted variables cleanly afterward:
        . .\scripts\hosted_onboarding_env.ps1 -Clear

    Guarantees:
    - Never modifies persistent .env (AUTH_PROVIDER stays local on disk).
    - Never points DATABASE_URL or AUTH_ONBOARDING_DATABASE_URL at port 5432 or database 'viora'.
    - Prompts securely for AUTH_SUPABASE_SECRET_KEY via Read-Host -AsSecureString without echoing or logging it.
#>
[CmdletBinding()]
param(
    [switch]$Clear,
    [switch]$SkipSecretPrompt
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

if ($Clear) {
    foreach ($name in @(
        "AUTH_PROVIDER",
        "AUTH_SUPABASE_URL",
        "AUTH_SUPABASE_ANON_KEY",
        "AUTH_SUPABASE_SECRET_KEY",
        "AUTH_SUPABASE_REDIRECT_URLS",
        "AUTH_COOKIE_SECURE",
        "DATABASE_URL",
        "AUTH_ONBOARDING_DATABASE_URL",
        "MIGRATION_DATABASE_URL",
        "VIORA_TEST_DATABASE_URL",
        "AUTH_SIGNING_KEY",
        "CORS_ORIGINS",
        "VIORA_HOSTED_ONBOARDING_OPT_IN",
        "VIORA_HOSTED_TEST_EMAIL",
        "VIORA_HOSTED_OWNER_EMAIL",
        "VIORA_HOSTED_OWNER_PASSWORD",
        "VIORA_HOSTED_INVITE_TOKEN_HASH",
        "VIORA_HOSTED_STUDENT_PASSWORD"
    )) {
        Remove-Item "Env:$name" -ErrorAction SilentlyContinue
    }
    Write-Host "Cleared process-local hosted authentication environment variables." -ForegroundColor Yellow
    return
}

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$MainEnvPath = Join-Path $RepoRoot ".env"
$HostedDbEnvPath = Join-Path $RepoRoot ".env.hosted.local"

if (-not (Test-Path $MainEnvPath)) {
    throw "Missing $MainEnvPath."
}
if (-not (Test-Path $HostedDbEnvPath)) {
    throw "Missing $HostedDbEnvPath. Run: python scripts/hosted_onboarding_db.py up"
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

$mainMap = Read-DotEnvMap $MainEnvPath
$hostedDbMap = Read-DotEnvMap $HostedDbEnvPath

if ($mainMap["AUTH_PROVIDER"] -and $mainMap["AUTH_PROVIDER"] -ne "local") {
    throw "Persistent .env has AUTH_PROVIDER=$($mainMap['AUTH_PROVIDER']); expected 'local'."
}

$dbUrl = $hostedDbMap["DATABASE_URL"]
$verifierUrl = $hostedDbMap["AUTH_ONBOARDING_DATABASE_URL"]
$migUrl = $hostedDbMap["MIGRATION_DATABASE_URL"]
if (-not $dbUrl -or -not $verifierUrl -or -not $migUrl) {
    throw "Incomplete disposable DB configuration in $HostedDbEnvPath."
}
if ($dbUrl -notmatch "@127\.0\.0\.1:55432/viora_test$" -or $verifierUrl -notmatch "@127\.0\.0\.1:55432/viora_test$") {
    throw "Safety check failed: disposable database URLs must target 127.0.0.1:55432/viora_test."
}

$supaUrl = $mainMap["AUTH_SUPABASE_URL"]
$anonKey = $mainMap["AUTH_SUPABASE_ANON_KEY"]
if (-not $supaUrl -or -not $anonKey) {
    throw "Missing AUTH_SUPABASE_URL or AUTH_SUPABASE_ANON_KEY in $MainEnvPath."
}
if (-not $anonKey.StartsWith("sb_publishable_")) {
    throw "AUTH_SUPABASE_ANON_KEY in .env must be a publishable key (sb_publishable_*)."
}

$env:AUTH_PROVIDER = "supabase"
$env:AUTH_SUPABASE_URL = $supaUrl
$env:AUTH_SUPABASE_ANON_KEY = $anonKey
$env:AUTH_SUPABASE_REDIRECT_URLS = "http://localhost:5173/auth/activate"
$env:AUTH_COOKIE_SECURE = "false"
$env:DATABASE_URL = $dbUrl
$env:AUTH_ONBOARDING_DATABASE_URL = $verifierUrl
$env:MIGRATION_DATABASE_URL = $migUrl
$env:VIORA_TEST_DATABASE_URL = $migUrl
$env:CORS_ORIGINS = "http://localhost:5173"
$env:PYTHONPATH = "backend"

if ($mainMap["AUTH_SIGNING_KEY"]) {
    $env:AUTH_SIGNING_KEY = $mainMap["AUTH_SIGNING_KEY"]
} else {
    $bytes = New-Object byte[] 32
    [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    $env:AUTH_SIGNING_KEY = [Convert]::ToBase64String($bytes)
}

if (-not $SkipSecretPrompt) {
    if (-not $env:AUTH_SUPABASE_SECRET_KEY) {
        $secure = Read-Host -Prompt "Enter server-only AUTH_SUPABASE_SECRET_KEY (sb_secret_...)" -AsSecureString
        $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
        try {
            $secretPlain = [Runtime.InteropServices.Marshal]::PtrToStringAuto($bstr)
        } finally {
            [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
        }
        if (-not $secretPlain -or -not $secretPlain.StartsWith("sb_secret_")) {
            Remove-Variable secretPlain -ErrorAction SilentlyContinue
            throw "Invalid AUTH_SUPABASE_SECRET_KEY: expected 'sb_secret_...'."
        }
        $env:AUTH_SUPABASE_SECRET_KEY = $secretPlain
        Remove-Variable secretPlain -ErrorAction SilentlyContinue
    }
}

Write-Host "Process-local hosted verification environment ready:" -ForegroundColor Green
Write-Host "  AUTH_PROVIDER                    = $env:AUTH_PROVIDER (process-local; .env stays local)"
Write-Host "  DATABASE_URL / VERIFIER     = 127.0.0.1:55432/viora_test (restricted roles)"
Write-Host "  AUTH_SUPABASE_REDIRECT_URLS = $env:AUTH_SUPABASE_REDIRECT_URLS"
Write-Host "  AUTH_COOKIE_SECURE          = $env:AUTH_COOKIE_SECURE"
Write-Host "  CORS_ORIGINS                = $env:CORS_ORIGINS"
if ($env:AUTH_SUPABASE_SECRET_KEY) {
    Write-Host "  AUTH_SUPABASE_SECRET_KEY         = [configured in memory only]"
} else {
    Write-Host "  AUTH_SUPABASE_SECRET_KEY         = [not set]"
}
