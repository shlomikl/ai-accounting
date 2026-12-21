<#
.SYNOPSIS
  Part 2 of migrating ai-accounting to native Docker Engine (docker-ce) inside Ubuntu WSL 2.
  Run this AFTER uninstalling Docker Desktop and completing 'wsl --install -d Ubuntu' (username/password created).
#>
param(
    [string]$Distro = "Ubuntu",
    [switch]$SkipImport
)

$ErrorActionPreference = "Stop"

$Root = "C:\git\ai-accounting"
$ExportDirWin = Join-Path $Root "backups\_wsl_migration"
$ExportDirWsl = "/mnt/c/git/ai-accounting/backups/_wsl_migration"
$ProjectDirWsl = "/mnt/c/git/ai-accounting"

# 1. Verify Ubuntu distro exists and is initialized
Write-Host "[1/6] Checking WSL distro '$Distro'..." -ForegroundColor Cyan
$distros = (& wsl.exe -l -q 2>$null) | ForEach-Object { ($_ -replace "`0", "").Trim() } | Where-Object { $_ }
if ($distros -notcontains $Distro) {
    throw "WSL distro '$Distro' not found. Run 'wsl --install -d $Distro' first, create your Linux user, then re-run this script."
}

& wsl.exe --set-default $Distro
$linuxUser = (& wsl.exe -d $Distro -e id -un 2>$null).Trim()
if (-not $linuxUser -or $linuxUser -eq "root") {
    Write-Warning "Default Ubuntu user is '$linuxUser'. Make sure you finished Ubuntu's initial user setup."
} else {
    Write-Host "      Default WSL distro set to '$Distro' (user: $linuxUser)." -ForegroundColor Green
}

# 2. Ensure systemd=true in /etc/wsl.conf
Write-Host "[2/6] Ensuring systemd is enabled in /etc/wsl.conf..." -ForegroundColor Cyan
$wslConfScript = @'
set -eu
if [ -f /etc/wsl.conf ] && grep -q '^systemd=true' /etc/wsl.conf; then
  echo "UNCHANGED"
  exit 0
fi
if [ -f /etc/wsl.conf ]; then
  if grep -q '^\[boot\]' /etc/wsl.conf; then
    sed -i '/^\[boot\]/a systemd=true' /etc/wsl.conf
  else
    printf '\n[boot]\nsystemd=true\n' >> /etc/wsl.conf
  fi
else
  printf '[boot]\nsystemd=true\n' > /etc/wsl.conf
fi
echo "CHANGED"
'@ -replace "`r`n", "`n"

$wslConfResult = ($wslConfScript | & wsl.exe -d $Distro -u root -e /bin/sh -c "tr -d '\015' | /bin/bash -s" | Out-String).Trim()
if ($LASTEXITCODE -ne 0) { throw "Failed to check/update /etc/wsl.conf" }
if ($wslConfResult -eq "CHANGED") {
    Write-Host "      Enabled systemd=true in /etc/wsl.conf; restarting WSL..." -ForegroundColor Yellow
    & wsl.exe --shutdown
    Start-Sleep -Seconds 3
} else {
    Write-Host "      systemd=true already configured." -ForegroundColor Green
}

# 3. Install native Docker Engine (docker-ce) + docker-compose-plugin inside Ubuntu
Write-Host "[3/6] Installing native Docker Engine (docker-ce) in '$Distro'..." -ForegroundColor Cyan
$installScript = @'
set -eu
if ! command -v docker >/dev/null 2>&1 || ! docker compose version >/dev/null 2>&1; then
    apt-get update
    apt-get install -y ca-certificates curl
    install -m 0755 -d /etc/apt/keyrings
    curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
    chmod a+r /etc/apt/keyrings/docker.asc
    . /etc/os-release
    echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu ${VERSION_CODENAME} stable" > /etc/apt/sources.list.d/docker.list
    apt-get update
    apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
fi
systemctl enable --now docker
'@ -replace "`r`n", "`n"

$installScript | & wsl.exe -d $Distro -u root -e /bin/sh -c "tr -d '\015' | /bin/bash -s"
if ($LASTEXITCODE -ne 0) { throw "Docker Engine installation failed in Ubuntu." }

if ($linuxUser -and $linuxUser -ne "root") {
    & wsl.exe -d $Distro -u root -e /usr/sbin/usermod -aG docker $linuxUser
    if ($LASTEXITCODE -ne 0) { throw "Failed to add $linuxUser to docker group." }
}

Write-Host "      Restarting WSL so docker group membership takes effect..." -ForegroundColor Yellow
& wsl.exe --shutdown
Start-Sleep -Seconds 3

& wsl.exe -d $Distro -u root -e /usr/bin/systemctl start docker
$dockerInfo = & wsl.exe -d $Distro -e /usr/bin/docker info --format "Server {{.ServerVersion}} | OS: {{.OperatingSystem}}"
if ($LASTEXITCODE -ne 0) { throw "Native Docker Engine check failed for user '$linuxUser'." }
Write-Host "      Native Docker Engine ready: $dockerInfo" -ForegroundColor Green

# 4. Import the 5 volume tarballs (if exported), otherwise prepare fresh volumes & restore DB dumps from backups/
$hasTarballs = (Test-Path (Join-Path $ExportDirWin "postgres_19_data.tar"))
$restoreFromDumps = $false
if (-not $SkipImport -and $hasTarballs) {
    Write-Host "[4/6] Importing Docker volumes from $ExportDirWin ..." -ForegroundColor Cyan
    $requiredTars = @("postgres_19_data.tar", "n8n_v2_data.tar", "caddy_data.tar", "caddy_config.tar", "ollama_data.tar")
    foreach ($f in $requiredTars) {
        if (-not (Test-Path (Join-Path $ExportDirWin $f))) {
            throw "Missing volume archive: $(Join-Path $ExportDirWin $f). Run Part 1 first (or pass -SkipImport)."
        }
    }

    $importScript = @'
set -eu
EXPORT_DIR="$1"
for v in postgres_19_data n8n_v2_data caddy_data caddy_config; do
  echo "  -> Importing ai-accounting_${v} ..."
  docker volume create \
    --label com.docker.compose.project=ai-accounting \
    --label com.docker.compose.volume="$v" \
    "ai-accounting_${v}" >/dev/null
  docker run --rm --entrypoint /bin/sh \
    -v "ai-accounting_${v}:/to" \
    -v "${EXPORT_DIR}:/in:ro" \
    postgres:19-alpine -c "tar -C /to -xpf /in/${v}.tar"
done

echo "  -> Importing ai-accounting_ollama_data (5.3 GB, please wait) ..."
docker volume create ai-accounting_ollama_data >/dev/null
docker run --rm --entrypoint /bin/sh \
  -v "ai-accounting_ollama_data:/to" \
  -v "${EXPORT_DIR}:/in:ro" \
  postgres:19-alpine -c "tar -C /to -xpf /in/ollama_data.tar"
'@ -replace "`r`n", "`n"

    $importScript | & wsl.exe -d $Distro -e /bin/sh -c "tr -d '\015' | /bin/bash -s -- '$ExportDirWsl'"
    if ($LASTEXITCODE -ne 0) { throw "Volume import failed." }
    Write-Host "      All 5 volumes imported cleanly." -ForegroundColor Green
} else {
    Write-Host "[4/6] No volume tarballs found in $ExportDirWin — initializing fresh volumes (will restore DB dumps from backups/ & pull Ollama models)..." -ForegroundColor Yellow
    & wsl.exe -d $Distro -e docker volume create ai-accounting_ollama_data | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "Failed to create ai-accounting_ollama_data volume." }
    $restoreFromDumps = $true
}

# 5. Build & start the ai-accounting stack on native Docker Engine
Write-Host "[5/6] Building and starting ai-accounting stack on native Docker Engine..." -ForegroundColor Cyan
& wsl.exe -d $Distro --cd $ProjectDirWsl -e docker compose up -d --build
if ($LASTEXITCODE -ne 0) { throw "docker compose up failed." }

if ($restoreFromDumps) {
    $backupsDir = Join-Path $Root "backups"
    $latestAccounting = Get-ChildItem $backupsDir -Filter "accounting_*.dump" -File -ErrorAction SilentlyContinue | Sort-Object LastWriteTime -Descending | Select-Object -First 1
    $latestN8n = Get-ChildItem $backupsDir -Filter "n8n_*.dump" -File -ErrorAction SilentlyContinue | Sort-Object LastWriteTime -Descending | Select-Object -First 1

    if ($latestAccounting) {
        Write-Host "      Restoring latest accounting DB backup: $($latestAccounting.Name) ..." -ForegroundColor Cyan
        powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $Root "scripts\restore_db.ps1") -DumpFile $latestAccounting.FullName -Database accounting -Force
        if ($LASTEXITCODE -ne 0) { throw "Failed to restore accounting database backup." }
        & wsl.exe -d $Distro --cd $ProjectDirWsl -e docker compose exec -T postgres /bin/sh /docker-entrypoint-initdb.d/03-init-readonly-role.sh
    } else {
        Write-Host "      No accounting_*.dump found in backups/; starting with fresh accounting DB." -ForegroundColor Yellow
    }

    if ($latestN8n) {
        Write-Host "      Restoring latest n8n DB backup: $($latestN8n.Name) ..." -ForegroundColor Cyan
        powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $Root "scripts\restore_db.ps1") -DumpFile $latestN8n.FullName -Database n8n -Force
        if ($LASTEXITCODE -ne 0) { throw "Failed to restore n8n database backup." }
    } else {
        Write-Host "      No n8n_*.dump found in backups/; starting with fresh n8n DB." -ForegroundColor Yellow
    }

    Write-Host "      Pulling Ollama models (qwen2.5:3b and gemma3:4b) into ai-accounting_ollama_data via temporary bridge container..." -ForegroundColor Cyan
    & wsl.exe -d $Distro -e /usr/bin/docker run --rm --entrypoint sh -v ai-accounting_ollama_data:/root/.ollama ollama/ollama:latest -ec 'ollama serve >/tmp/ollama.log 2>&1 & pid=$!; for i in $(seq 1 30); do ollama list >/dev/null 2>&1 && break; sleep 1; done; ollama pull qwen2.5:3b; ollama pull gemma3:4b; kill $pid || true'
    if ($LASTEXITCODE -ne 0) { throw "Failed to pull Ollama models." }
}

# 6. Collect fresh host_info.json and verify API health
Write-Host "[6/6] Updating host_info.json and verifying stack health..." -ForegroundColor Cyan
powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $Root "scripts\collect_host_info.ps1")

$ready = $false
$prevEap = $ErrorActionPreference
$ErrorActionPreference = "Continue"
for ($i = 0; $i -lt 35; $i++) {
    & wsl.exe -d $Distro --cd $ProjectDirWsl -e docker compose exec -T accounting-api python -c "import httpx; r=httpx.get('https://localhost:8443/api/health', verify='/certs/ca.crt', timeout=2); assert r.json().get('ok')" 2>$null
    if ($LASTEXITCODE -eq 0) { $ready = $true; break }
    Start-Sleep -Seconds 2
}
$ErrorActionPreference = $prevEap

& wsl.exe -d $Distro --cd $ProjectDirWsl -e docker compose ps

if ($ready) {
    Write-Host "`nMigration complete! ai-accounting is running on native Docker Engine inside Ubuntu WSL 2." -ForegroundColor Green
    Write-Host "  Dashboard : https://localhost"
    Write-Host "  n8n       : https://n8n.localhost"
    Write-Host "  Mailpit   : https://mail.localhost"
    Write-Host "`nOnce verified, you can delete the temporary export folder to reclaim ~5.4 GB:" -ForegroundColor Yellow
    Write-Host "  Remove-Item -Recurse -Force '$ExportDirWin'"
} else {
    Write-Warning "accounting-api did not report healthy within 70s. Check: wsl -d $Distro --cd $ProjectDirWsl -- docker compose logs accounting-api"
}
