[CmdletBinding()]
param(
    [string]$Destination,
    [switch]$CheckOnly
)
$ErrorActionPreference = 'Stop'
$python = Join-Path $PSScriptRoot '..\.venv\Scripts\python.exe'
$arguments = @('-B', (Join-Path $PSScriptRoot 'workbench_backup.py'), 'backup')
if ($Destination) { $arguments += @('--destination', $Destination) }
if ($CheckOnly) { $arguments += '--check-only' }
& $python @arguments
if ($LASTEXITCODE -ne 0) { throw "Workbench backup failed ($LASTEXITCODE)" }
