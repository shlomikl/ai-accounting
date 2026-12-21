<#
.SYNOPSIS
  Collects host Windows, WSL Ubuntu, Docker, CPU, and RAM metadata into data\host_info.json
  so the Diagnostics ZIP includes complete host version details.
#>
$ErrorActionPreference = "SilentlyContinue"
$Root = "C:\git\ai-accounting"
. (Join-Path $PSScriptRoot "docker_wsl.ps1")
$distro = Get-WslDistroName
New-Item -ItemType Directory -Force -Path (Join-Path $Root "data") | Out-Null

$os = Get-CimInstance Win32_OperatingSystem
$cpu = Get-CimInstance Win32_Processor | Select-Object -First 1
$cs = Get-CimInstance Win32_ComputerSystem
$dockerVer = (Invoke-Docker version --format '{{.Server.Version}}' 2>$null)
$composeVer = (Invoke-Docker compose version --short 2>$null)
$wslOs = (& wsl.exe -d $distro -e bash -c "grep -E '^(PRETTY_NAME|VERSION_ID)=' /etc/os-release 2>/dev/null" 2>$null) -join "; "

$info = [ordered]@{
    collected_at = (Get-Date).ToString("o")
    windows_caption = $os.Caption
    windows_version = $os.Version
    windows_build = $os.BuildNumber
    wsl_ubuntu = $wslOs
    docker_engine_version = $dockerVer
    docker_compose_version = $composeVer
    cpu = $cpu.Name
    logical_cores = $cpu.NumberOfLogicalProcessors
    ram_gb = [math]::Round($cs.TotalPhysicalMemory / 1GB, 1)
}

$outPath = Join-Path $Root "data\host_info.json"
$info | ConvertTo-Json -Depth 3 | Set-Content -Path $outPath -Encoding UTF8
Write-Host "Host info saved to $outPath" -ForegroundColor Green
