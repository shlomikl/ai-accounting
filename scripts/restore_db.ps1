<#
.SYNOPSIS
  Restores a verified pg_dump custom archive into PostgreSQL over TLS.
.EXAMPLE
  .\scripts\restore_db.ps1 -DumpFile C:\git\ai-accounting\backups\accounting_20261214_020000.dump -Database accounting
#>
param(
    [Parameter(Mandatory = $true)]
    [string]$DumpFile,
    [ValidateSet("accounting", "n8n")]
    [string]$Database = "accounting",
    [switch]$Force
)

$ErrorActionPreference = "Stop"
Set-Location "C:\git\ai-accounting"
. (Join-Path $PSScriptRoot "docker_wsl.ps1")
Ensure-WslDocker

if (-not (Test-Path $DumpFile)) {
    throw "Dump file not found: $DumpFile"
}

$shaFile = "$DumpFile.sha256"
if (Test-Path $shaFile) {
    $expected = ((Get-Content $shaFile -Raw).Trim() -split "\s+")[0].ToLower()
    $actual = (Get-FileHash -Path $DumpFile -Algorithm SHA256).Hash.ToLower()
    if ($expected -ne $actual) {
        throw "SHA-256 mismatch for $DumpFile! Expected $expected, got $actual"
    }
    Write-Host "SHA-256 checksum verified: $actual" -ForegroundColor Green
}

if (-not $Force) {
    $ans = Read-Host "Restore '$DumpFile' into database '$Database' (THIS OVERWRITES CURRENT DATA)? Type YES to continue"
    if ($ans -ne "YES") {
        Write-Host "Aborted." -ForegroundColor Yellow
        exit 0
    }
}

$leaf = Split-Path $DumpFile -Leaf
$inContainerPath = "/backups/$leaf"
$backupsRoot = (Resolve-Path "C:\git\ai-accounting\backups").Path
$dumpResolved = (Resolve-Path $DumpFile).Path
if (-not $dumpResolved.StartsWith($backupsRoot, [System.StringComparison]::OrdinalIgnoreCase)) {
    Copy-Item $dumpResolved -Destination (Join-Path $backupsRoot $leaf) -Force
}

Write-Host "Stopping API/worker/n8n services cleanly before restore..." -ForegroundColor Cyan
Invoke-Docker compose stop accounting-api invoice-worker n8n

$targetOwner = if ($Database -eq "n8n") { "n8n_app" } else { "accounting_app" }

try {
    Write-Host "Restoring $inContainerPath into database '$Database' (owner '$targetOwner')..." -ForegroundColor Cyan
    $pgEnv = "PGHOST=`${POSTGRES_HOST:-postgres} PGPORT=`${POSTGRES_PORT:-5432} PGUSER=`${POSTGRES_BACKUP_USER:-postgres} PGPASSWORD=`${POSTGRES_SUPER_PASSWORD} PGSSLMODE=`${POSTGRES_SSLMODE:-verify-full} PGSSLROOTCERT=`${POSTGRES_SSLROOTCERT:-/certs/ca.crt}"

    $resetSchemaSql = "DROP SCHEMA IF EXISTS public CASCADE; CREATE SCHEMA public AUTHORIZATION $targetOwner; GRANT ALL ON SCHEMA public TO $targetOwner;"
    $resetSchemaSql | Invoke-Docker compose exec -T pg-backup /bin/sh -c "$pgEnv psql -v ON_ERROR_STOP=1 -d '$Database'"
    if ($LASTEXITCODE -ne 0) { throw "Schema reset failed with exit code $LASTEXITCODE" }

    Invoke-Docker compose exec -T pg-backup /bin/sh -c "$pgEnv pg_restore --no-owner --no-privileges --exit-on-error -d '$Database' '$inContainerPath'"
    if ($LASTEXITCODE -ne 0) { throw "pg_restore failed with exit code $LASTEXITCODE" }

    $chownSql = @"
DO `$`$
DECLARE r RECORD;
BEGIN
  FOR r IN SELECT tablename FROM pg_tables WHERE schemaname = 'public' LOOP
    EXECUTE format('ALTER TABLE public.%I OWNER TO $targetOwner', r.tablename);
  END LOOP;
  FOR r IN SELECT sequence_name FROM information_schema.sequences WHERE sequence_schema = 'public' LOOP
    EXECUTE format('ALTER SEQUENCE public.%I OWNER TO $targetOwner', r.sequence_name);
  END LOOP;
  FOR r IN SELECT table_name FROM information_schema.views WHERE table_schema = 'public' LOOP
    EXECUTE format('ALTER VIEW public.%I OWNER TO $targetOwner', r.table_name);
  END LOOP;
END `$`$;
"@
    $chownSql | Invoke-Docker compose exec -T pg-backup /bin/sh -c "$pgEnv psql -v ON_ERROR_STOP=1 -d '$Database'"
    if ($LASTEXITCODE -ne 0) { throw "Ownership reassignment failed with exit code $LASTEXITCODE" }
    Write-Host "Restore succeeded!" -ForegroundColor Green
} finally {
    Write-Host "Starting API/worker/n8n services..." -ForegroundColor Cyan
    Invoke-Docker compose up -d accounting-api invoice-worker n8n
}
