<#
.SYNOPSIS
  Runs an immediate compressed, SHA-256 verified pg_dump backup of accounting & n8n databases.
#>
$ErrorActionPreference = "Stop"
Set-Location "C:\git\ai-accounting"
. (Join-Path $PSScriptRoot "docker_wsl.ps1")
Ensure-WslDocker

Write-Host "Running immediate TLS-encrypted pg_dump backup..." -ForegroundColor Cyan
Invoke-Docker compose exec -T pg-backup /bin/sh /usr/local/bin/backup.sh
if ($LASTEXITCODE -ne 0) { throw "pg-backup execution failed" }

Write-Host "`nLatest backups in C:\git\ai-accounting\backups:" -ForegroundColor Green
Get-ChildItem "C:\git\ai-accounting\backups" -Include "*.dump","archive_*.tar.gz" -File |
    Sort-Object LastWriteTime -Descending |
    Select-Object -First 9 Name, @{N="SizeKB";E={[math]::Round($_.Length/1024, 1)}}, LastWriteTime |
    Format-Table -AutoSize
