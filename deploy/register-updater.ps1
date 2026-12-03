param([Parameter(Mandatory)][string]$StateDirectory)

$ErrorActionPreference = 'Stop'
$root = (Resolve-Path -LiteralPath $StateDirectory).Path
$program = Join-Path $root 'site_updater.py'
if (!(Test-Path -LiteralPath (Join-Path $root 'installation.json')) -or !(Test-Path -LiteralPath $program)) {
    throw 'Complete the SolveTrail baseline installation first.'
}
$python = (Get-Command python.exe -CommandType Application | Select-Object -First 1).Source
$user = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$action = New-ScheduledTaskAction -Execute $python -Argument ('"{0}" serve --home "{1}"' -f $program, $root)
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
$options = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -StartWhenAvailable -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -MultipleInstances IgnoreNew -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Register-ScheduledTask -TaskName 'SolveTrail Site Updater' -Action $action -Trigger $trigger -Settings $options -User $user -RunLevel Limited -Force | Out-Null
Start-ScheduledTask -TaskName 'SolveTrail Site Updater'
