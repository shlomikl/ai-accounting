<#
.SYNOPSIS
  Starts the hardened AI Accounting Demo v2 stack, collects host info,
  warms up the local AI model, and opens HTTPS browser tabs.
#>
$ErrorActionPreference = "Stop"
Set-Location "C:\git\ai-accounting"
. (Join-Path $PSScriptRoot "scripts\docker_wsl.ps1")
Ensure-WslDocker

if (-not (Test-Path ".env") -or -not (Test-Path "certs\ca.crt")) {
    Write-Host "Bootstrapping secrets and local CA certificates..." -ForegroundColor Cyan
    python scripts\init_security.py
}

Write-Host "Collecting host OS/Docker version metadata..." -ForegroundColor Cyan
powershell -NoProfile -ExecutionPolicy Bypass -File "C:\git\ai-accounting\scripts\collect_host_info.ps1"

Write-Host "Starting AI Accounting Demo v2 containers..." -ForegroundColor Cyan
$useGpu = $false
if ((Test-Path "docker-compose.gpu.yml") -and (Get-Command nvidia-smi -ErrorAction SilentlyContinue)) {
    Invoke-Docker run --rm --gpus all --entrypoint nvidia-smi ollama/ollama:latest >$null 2>&1
    if ($LASTEXITCODE -eq 0) {
        $useGpu = $true
    }
}
if ($useGpu) {
    Write-Host "NVIDIA GPU detected in Docker — enabling GPU acceleration for Ollama" -ForegroundColor Green
    Invoke-Docker compose -f docker-compose.yml -f docker-compose.gpu.yml up -d
} else {
    Invoke-Docker compose up -d
}

Write-Host "Waiting for Accounting API (HTTPS via Caddy load balancer)..." -ForegroundColor Cyan
$ready = $false
for ($i = 0; $i -lt 35; $i++) {
    try {
        Invoke-Docker compose exec -T accounting-api python -c "import httpx; r=httpx.get('https://localhost:8443/api/health', verify='/certs/ca.crt', timeout=2); assert r.json().get('ok')" 2>$null
        if ($LASTEXITCODE -eq 0) { $ready = $true; break }
    } catch {}
    Start-Sleep -Seconds 2
}
if (-not $ready) {
    Write-Error "accounting-api did not become healthy in time."
    exit 1
}

Write-Host "Warming up Ollama model..." -ForegroundColor Cyan
try {
    Invoke-Docker compose exec -T accounting-api python -c "from app.main import _warmup_impl; print(_warmup_impl())"
    Write-Host "Model ready!" -ForegroundColor Green
} catch {
    Write-Warning "Model warmup warning: $_"
}

Start-Process "https://localhost"
Start-Process "https://n8n.localhost"
Start-Process "https://mail.localhost"

Write-Host "All set! Browser tabs opened (HTTPS)." -ForegroundColor Green
