[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$Backup,
    [string]$KeyFile
)
$ErrorActionPreference = 'Stop'
$python = Join-Path $PSScriptRoot '..\.venv\Scripts\python.exe'
$arguments = @('-B', (Join-Path $PSScriptRoot 'workbench_backup.py'), 'verify', '--backup', $Backup)
if ($KeyFile) { $arguments += @('--key-file', $KeyFile) }
& $python @arguments
if ($LASTEXITCODE -ne 0) { throw "Workbench verification failed ($LASTEXITCODE)" }
