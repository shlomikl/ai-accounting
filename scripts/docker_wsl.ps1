<#
.SYNOPSIS
  Shared helper for running Docker commands against native Docker Engine inside Ubuntu WSL 2.
  Dot-source this file and call Invoke-Docker / Ensure-WslDocker.
#>

function Get-WslDistroName {
    if ($env:AI_ACCOUNTING_WSL_DISTRO) { return $env:AI_ACCOUNTING_WSL_DISTRO }
    return "Ubuntu"
}

function ConvertTo-WslPath {
    param([string]$WindowsPath)
    if ($WindowsPath -match '^([A-Za-z]):\\?(.*)$') {
        $drive = $Matches[1].ToLower()
        $rest = ($Matches[2] -replace '\\', '/').TrimStart('/')
        if ($rest) { return "/mnt/$drive/$rest" }
        return "/mnt/$drive"
    }
    return "/mnt/c/git/ai-accounting"
}

function Ensure-WslDocker {
    $distro = Get-WslDistroName
    & wsl.exe -d $distro -u root -e systemctl is-active --quiet docker 2>$null
    if ($LASTEXITCODE -ne 0) {
        Write-Host "Starting native Docker Engine in WSL ($distro)..." -ForegroundColor Cyan
        & wsl.exe -d $distro -u root -e systemctl start docker
        if ($LASTEXITCODE -ne 0) {
            throw "Failed to start Docker Engine in WSL distro '$distro'. Ensure docker-ce and systemd are enabled."
        }
    }
}

# Simple function (no CmdletBinding/param) so flags like -d, -T, -f, --rm pass straight to docker untouched.
# Uses wsl.exe -e (--exec) so Ubuntu's login shell does NOT expand $VARs or strip quotes before docker runs.
function Invoke-Docker {
    $distro = Get-WslDistroName
    $wslDir = ConvertTo-WslPath (Get-Location).Path
    if ($MyInvocation.ExpectingInput) {
        $stdinText = (@($input) -join "`n")
        $stdinText | & wsl.exe -d $distro --cd $wslDir -e docker @args
    } else {
        & wsl.exe -d $distro --cd $wslDir -e docker @args
    }
}
