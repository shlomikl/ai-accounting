<#
.SYNOPSIS
  Resets the AI Accounting Demo v2 back to a clean starting state.
  -ResetAll also resets users (back to admin/admin), settings, and synced customers.
  -Preload drops all sample invoices immediately.
#>
param(
    [switch]$Preload,
    [switch]$ResetAll
)

$ErrorActionPreference = "Stop"
$Root = "C:\git\ai-accounting"
Set-Location $Root
. (Join-Path $Root "scripts\docker_wsl.ps1")
Ensure-WslDocker
$InputDir = Join-Path $Root "input_invoices"
$SamplesDir = Join-Path $Root "demo_samples"

Write-Host "Resetting PostgreSQL database, processed folders, and exports..." -ForegroundColor Cyan
if ($ResetAll) {
    Invoke-Docker compose exec -T accounting-api python -m app.cli reset --all
} else {
    Invoke-Docker compose exec -T accounting-api python -m app.cli reset
}
if ($LASTEXITCODE -ne 0) { throw "Database reset failed" }

Write-Host "Clearing Mailpit inbox (over TLS)..." -ForegroundColor Cyan
Invoke-Docker compose exec -T accounting-api python -c "import httpx; httpx.delete('https://mailpit:8025/api/v1/messages', verify='/certs/ca.crt', timeout=10).raise_for_status()"

Write-Host "Cleaning input_invoices and processed_invoices..." -ForegroundColor Cyan
if (Test-Path $InputDir) {
    Get-ChildItem -Path $InputDir -Force | Remove-Item -Recurse -Force
}
$ProcDir = Join-Path $Root "processed_invoices"
if (Test-Path $ProcDir) {
    Get-ChildItem -Path $ProcDir -Force | Remove-Item -Recurse -Force
}
$Clients = @("זיהוי_אוטומטי", "מסעדת_הגפן", "דני_כהן_הנדסת_חשמל", "סטודיו_נוגה_עיצוב")
foreach ($c in $Clients) {
    New-Item -ItemType Directory -Force -Path (Join-Path $InputDir $c) | Out-Null
}

Write-Host "Warming up Ollama model in memory (over internal TLS)..." -ForegroundColor Cyan
try {
    Invoke-Docker compose exec -T accounting-api python -c "from app.main import _warmup_impl; print(_warmup_impl())"
    Write-Host "Ollama model warmed up and ready!" -ForegroundColor Green
} catch {
    Write-Warning "Warmup warning: $_"
}

if ($Preload) {
    Write-Host "Preloading demo sample invoices into input_invoices..." -ForegroundColor Yellow
    foreach ($c in @("מסעדת_הגפן", "דני_כהן_הנדסת_חשמל", "סטודיו_נוגה_עיצוב")) {
        $src = Join-Path $SamplesDir $c
        $dst = Join-Path $InputDir $c
        if (Test-Path $src) {
            Get-ChildItem -Path $src -File | ForEach-Object {
                if ($_.Name -ne "document_copy.pdf") {
                    Copy-Item $_.FullName -Destination (Join-Path $dst $_.Name) -Force
                }
            }
        }
    }
    Start-Sleep -Seconds 3
    $dup = Join-Path $SamplesDir "מסעדת_הגפן\document_copy.pdf"
    if (Test-Path $dup) {
        Copy-Item $dup -Destination (Join-Path $InputDir "מסעדת_הגפן\document_copy.pdf") -Force
    }
    Write-Host "Demo files dropped! Watch https://localhost" -ForegroundColor Green
} else {
    Write-Host ""
    Write-Host "Demo is clean and ready!" -ForegroundColor Green
    Write-Host "  Dashboard : https://localhost"
    Write-Host "  n8n       : https://n8n.localhost"
    Write-Host "  Mailpit   : https://mail.localhost"
    if ($ResetAll) {
        Write-Host "  Default login: admin / admin (password change required on first login)" -ForegroundColor Yellow
    }
}
