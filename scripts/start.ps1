[CmdletBinding()]
param([switch]$OpenBrowser)
. "$PSScriptRoot\workbench.ps1"
Assert-LocalDocker
Start-WorkbenchStack (Get-WorkbenchConfig) $false $OpenBrowser.IsPresent
