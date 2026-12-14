# Recova secrets for Fly.io, taken from the local .env without printing them
# (only the key names and the new API token are shown).
#
#   cd backend; .\deploy\fly-secrets.ps1              # app recova-api
#   .\deploy\fly-secrets.ps1 -App another-name
#
# ASCII only on purpose: Windows PowerShell 5.1 reads scripts without a BOM as ANSI,
# so non-Latin text would break parsing. Works in Windows PowerShell 5.1 and PowerShell 7.
#
# From .env: database URLs (Neon), Anthropic key and model, Telegram bot token.
# GC_API_TOKEN (access to the API and the site from the internet) is generated anew and shown ONCE:
# keep it in a password manager, the site asks for it once.
# Values reach flyctl on standard input (`fly secrets import`), not on the command line.
# The running Machine is restarted with the new secrets right away (a few seconds offline);
# -Stage only saves them, to apply later with `fly secrets deploy` or `fly deploy`.

param(
    [string]$App = "recova-api",
    [string]$EnvFile = (Join-Path $PSScriptRoot "..\..\.env"),
    [switch]$Stage
)

$ErrorActionPreference = "Stop"
$keys = @("GC_DATABASE_URL", "GC_DATABASE_URL_DIRECT", "GC_ANTHROPIC_API_KEY", "GC_LLM_MODEL", "GC_TELEGRAM_BOT_TOKEN")

if (-not (Test-Path $EnvFile)) { throw "No .env file at $EnvFile" }
$values = @{}
foreach ($line in Get-Content $EnvFile -Encoding UTF8) {
    if ($line -match '^\s*([A-Z_]+)\s*=\s*(.*)$' -and $keys -contains $Matches[1]) {
        $v = $Matches[2].Trim().Trim('"').Trim("'")
        if ($v) { $values[$Matches[1]] = $v }
    }
}

# 32 random bytes -> URL-safe token. RandomNumberGenerator.Create() exists in .NET Framework and .NET.
$bytes = New-Object byte[] 32
$rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
$rng.GetBytes($bytes)
$rng.Dispose()
$apiToken = [Convert]::ToBase64String($bytes).TrimEnd("=").Replace("+", "-").Replace("/", "_")
$values["GC_API_TOKEN"] = $apiToken

foreach ($k in @($values.Keys)) {
    if ($values[$k] -match '"') { throw "$k contains a double quote - set it by hand: fly secrets set" }
}
$payload = ($values.GetEnumerator() | ForEach-Object { "$($_.Key)=`"$($_.Value)`"" }) -join "`n"
$importArgs = @("secrets", "import", "-a", $App)
if ($Stage) { $importArgs += "--stage" }
$payload | & flyctl @importArgs
if ($LASTEXITCODE -ne 0) { throw "flyctl secrets import failed" }

if ($Stage) {
    Write-Host ("Secrets staged for {0} (apply: fly secrets deploy -a {0}): {1}" -f $App, ($values.Keys -join ", "))
} else {
    Write-Host ("Secrets set and applied for {0}: {1}" -f $App, ($values.Keys -join ", "))
}
$missing = $keys | Where-Object { -not $values.ContainsKey($_) }
if ($missing) { Write-Host ("Not in .env (not set): {0}" -f ($missing -join ", ")) }
Write-Host ""
Write-Host "API and site access token (shown once - save it now):"
Write-Host $apiToken
