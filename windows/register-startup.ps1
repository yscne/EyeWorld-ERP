# Starts Silvan Eye World (OptiFlow.exe in this folder) whenever Windows starts,
# before anyone signs in, and keeps it running for as long as the computer is on.
# Run register-startup.bat as administrator; running it again replaces the task.

$ErrorActionPreference = "Stop"
$name = "SilvanEyeWorld"
$exe = Join-Path $PSScriptRoot "OptiFlow.exe"

$me = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $me.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw "Right-click register-startup.bat and choose 'Run as administrator'."
}
if (-not (Test-Path $exe)) {
    throw "OptiFlow.exe is not in $PSScriptRoot. Keep this file next to it."
}

$action = New-ScheduledTaskAction -Execute $exe -Argument "--port 8001 --no-browser" -WorkingDirectory $PSScriptRoot
$trigger = New-ScheduledTaskTrigger -AtStartup
$runAs = New-ScheduledTaskPrincipal -UserId "SYSTEM" -LogonType ServiceAccount -RunLevel Highest
# Windows' defaults for a task would stop the program after 3 days and when the
# computer runs on battery (a UPS or a laptop), and run it at low priority.
$settings = New-ScheduledTaskSettingsSet `
    -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) `
    -MultipleInstances IgnoreNew `
    -Priority 4

Register-ScheduledTask -TaskName $name -Action $action -Trigger $trigger -Principal $runAs -Settings $settings `
    -Description "Silvan Eye World: starts with Windows and keeps running." -Force | Out-Null
Write-Host "Silvan Eye World now starts by itself when Windows starts, and keeps running."
