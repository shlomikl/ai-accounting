<#
.SYNOPSIS
  Exports Antigravity config/chat context and the AI Accounting Demo environment into a
  portable, SHA-256 verified migration bundle for moving to a new Windows laptop.
.EXAMPLE
  .\scripts\export_migration.ps1
  .\scripts\export_migration.ps1 -IncludeOllamaModels
#>
param(
    [string]$OutputDir = "",
    [string]$ProjectDir = "",
    [string]$GeminiDir = "",
    [switch]$IncludeOllamaModels,
    [switch]$SkipDbBackup,
    [switch]$IncludeAllBackups,
    [switch]$ConversationsOnly
)

$ErrorActionPreference = "Stop"
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RootDir = if ($ProjectDir) { $ProjectDir } else { Split-Path -Parent $ScriptDir }
Set-Location $RootDir

$pyArgs = @((Join-Path $ScriptDir "migrate_env.py"), "export", "--project-dir", $RootDir)
if ($GeminiDir) { $pyArgs += @("--gemini-dir", $GeminiDir) }
if ($OutputDir) { $pyArgs += @("--output-dir", $OutputDir) }
if ($IncludeOllamaModels) { $pyArgs += "--include-ollama-models" }
if ($SkipDbBackup) { $pyArgs += "--skip-db-backup" }
if ($IncludeAllBackups) { $pyArgs += "--include-all-backups" }
if ($ConversationsOnly) { $pyArgs += "--conversations-only" }

& python @pyArgs
if ($LASTEXITCODE -ne 0) {
    throw "Migration export failed with exit code $LASTEXITCODE"
}
