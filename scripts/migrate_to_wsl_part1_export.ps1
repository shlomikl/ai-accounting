<#
.SYNOPSIS
  Part 1 of migrating ai-accounting from Docker Desktop to native Docker Engine in Ubuntu WSL 2.
  Run this BEFORE quitting/uninstalling Docker Desktop.
#>
$ErrorActionPreference = "Stop"

$Root = "C:\git\ai-accounting"
$ExportDir = Join-Path $Root "backups\_wsl_migration"
$Volumes = @("postgres_19_data", "n8n_v2_data", "caddy_data", "caddy_config", "ollama_data")

if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
    throw "Windows 'docker' CLI not found. Docker Desktop must still be installed and running for Part 1."
}

Set-Location $Root
New-Item -ItemType Directory -Force -Path $ExportDir | Out-Null

Write-Host "[1/3] Stopping ai-accounting stack on Docker Desktop cleanly..." -ForegroundColor Cyan
docker compose down
if ($LASTEXITCODE -ne 0) { throw "docker compose down failed." }

Write-Host "[2/3] Exporting all 5 Docker volumes to $ExportDir ..." -ForegroundColor Cyan
foreach ($v in $Volumes) {
    $volName = "ai-accounting_$v"
    $tarFile = Join-Path $ExportDir "$v.tar"
    Write-Host "      Exporting $volName -> $v.tar ..." -ForegroundColor Yellow
    docker run --rm --entrypoint /bin/sh `
        -v "${volName}:/from:ro" `
        -v "${ExportDir}:/out" `
        postgres:19-alpine -c "tar -C /from -cf /out/${v}.tar ."
    if ($LASTEXITCODE -ne 0) { throw "Failed to export volume $volName" }
    if (-not (Test-Path $tarFile) -or (Get-Item $tarFile).Length -eq 0) {
        throw "Exported archive is missing or empty: $tarFile"
    }
}

Write-Host "`n[3/3] Export complete! Archive summary:" -ForegroundColor Green
Get-ChildItem $ExportDir -Filter "*.tar" |
    Select-Object Name, @{N="SizeMB";E={[math]::Round($_.Length / 1MB, 2)}}, LastWriteTime |
    Format-Table -AutoSize

Write-Host "Next steps:" -ForegroundColor Cyan
Write-Host "  1. Quit Docker Desktop (tray icon -> Quit) and uninstall it in Windows Settings -> Apps."
Write-Host "  2. Install Ubuntu in WSL 2 (and create your Linux username & password):"
Write-Host "       wsl --install -d Ubuntu"
Write-Host "  3. After Ubuntu setup finishes, run Part 2 in PowerShell:"
Write-Host "       powershell -ExecutionPolicy Bypass -File C:\git\ai-accounting\scripts\migrate_to_wsl_part2_ubuntu.ps1"
