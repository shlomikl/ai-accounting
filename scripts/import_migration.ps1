<#
.SYNOPSIS
  Verifies and imports an Antigravity & AI Accounting Demo migration bundle onto a new Windows laptop.
.EXAMPLE
  .\scripts\import_migration.ps1 -BundleZip "D:\transfer\ai-accounting-migration_20261217_094000.zip"
  .\scripts\import_migration.ps1 -BundleZip "C:\transfer\bundle.zip" -TargetProjectDir "C:\git\ai-accounting"
#>
param(
    [Parameter(Mandatory = $true)]
    [string]$BundleZip,
    [string]$TargetProjectDir = "",
    [string]$TargetGeminiDir = "",
    [switch]$SkipAntigravity,
    [switch]$SkipProject,
    [switch]$SkipDockerRestore,
    [switch]$SkipCaInstall,
    [switch]$SkipMcpVenv,
    [switch]$Force
)

$ErrorActionPreference = "Stop"
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path

$pyArgs = @((Join-Path $ScriptDir "migrate_env.py"), "import", "--bundle", $BundleZip)
if ($TargetProjectDir) { $pyArgs += @("--target-project-dir", $TargetProjectDir) }
if ($TargetGeminiDir) { $pyArgs += @("--target-gemini-dir", $TargetGeminiDir) }
if ($SkipAntigravity) { $pyArgs += "--skip-antigravity" }
if ($SkipProject) { $pyArgs += "--skip-project" }
if ($SkipDockerRestore) { $pyArgs += "--skip-docker-restore" }
if ($SkipCaInstall) { $pyArgs += "--skip-ca-install" }
if ($SkipMcpVenv) { $pyArgs += "--skip-mcp-venv" }
if ($Force) { $pyArgs += "--force" }

& python @pyArgs
if ($LASTEXITCODE -ne 0) {
    throw "Migration import failed with exit code $LASTEXITCODE"
}
