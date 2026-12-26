[CmdletBinding()]
param()
. "$PSScriptRoot\workbench.ps1"
Assert-LocalDocker
$config = Get-WorkbenchConfig
$null = Get-WorkbenchContainers $config.Name
Show-WorkbenchStatus $config
