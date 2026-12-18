# Release check: register the start-up task for a built OptiFlow.exe, confirm
# Windows kept its settings, and that starting the task starts the program.
param([Parameter(Mandatory = $true)][string]$Exe)
$ErrorActionPreference = "Stop"
$dir = Join-Path $env:RUNNER_TEMP "startup-check"
New-Item -ItemType Directory -Force -Path $dir | Out-Null
Copy-Item $Exe (Join-Path $dir "OptiFlow.exe")
Copy-Item (Join-Path $PSScriptRoot "register-startup.ps1") $dir
& (Join-Path $dir "register-startup.ps1")

$task = Get-ScheduledTask -TaskName "SilvanEyeWorld"
$s = $task.Settings
$bad = @()
if ($s.ExecutionTimeLimit -ne "PT0S") { $bad += "time limit is '$($s.ExecutionTimeLimit)'" }
if ($s.DisallowStartIfOnBatteries) { $bad += "does not start on battery" }
if ($s.StopIfGoingOnBatteries) { $bad += "stops on battery" }
if ($s.Priority -ne 4) { $bad += "priority is $($s.Priority)" }
if ($task.Principal.UserId -ne "SYSTEM") { $bad += "runs as '$($task.Principal.UserId)'" }
if ($task.Triggers[0].CimClass.CimClassName -ne "MSFT_TaskBootTrigger") { $bad += "trigger is $($task.Triggers[0].CimClass.CimClassName)" }
if ($task.Actions[0].Execute -ne (Join-Path $dir "OptiFlow.exe")) { $bad += "runs '$($task.Actions[0].Execute)'" }
if ($bad) { throw "Start-up task is wrong: $($bad -join '; ')" }
Write-Host "[OK] start-up task settings"

Start-ScheduledTask -TaskName "SilvanEyeWorld"
$up = $false
foreach ($i in 1..90) {
    try { if ((Invoke-WebRequest -UseBasicParsing -TimeoutSec 3 "http://127.0.0.1:8001/healthz").StatusCode -eq 200) { $up = $true; break } } catch { }
    Start-Sleep -Seconds 1
}
Stop-ScheduledTask -TaskName "SilvanEyeWorld"
cmd /c "taskkill /F /IM OptiFlow.exe >nul 2>&1"
Unregister-ScheduledTask -TaskName "SilvanEyeWorld" -Confirm:$false
if (-not $up) { throw "Starting the task did not start the program" }
Write-Host "[OK] the task starts the program"
$global:LASTEXITCODE = 0
