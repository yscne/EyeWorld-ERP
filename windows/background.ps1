# The part of Silvan Eye World that runs in the background (OptiFlow.exe): find an
# earlier install, stop it, start it with Windows, remove it. Setup runs this as
# administrator. What went wrong is written to -Out for setup to show.
param(
    [Parameter(Mandatory = $true)][ValidateSet("FindOld", "Stop", "StartOld", "Register", "Remove")][string]$Do,
    [string]$Exe,
    [string]$Data,
    [string]$Out
)
$ErrorActionPreference = "Stop"
$name = "SilvanEyeWorld"
$port = 8001

function Tell([string]$text) {
    Write-Host $text
    if ($Out) { [IO.File]::WriteAllText($Out, $text) }
}

function Find-Task { Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue }

function Test-Answers {
    try { return (Invoke-WebRequest -UseBasicParsing -TimeoutSec 3 "http://127.0.0.1:$port/healthz").StatusCode -eq 200 }
    catch { return $false }
}

function Stop-Background {
    if (Find-Task) { Stop-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue }
    foreach ($i in 1..40) {
        $running = @(Get-Process -Name "OptiFlow" -ErrorAction SilentlyContinue)
        if (-not $running) { return }
        $running | Stop-Process -Force -ErrorAction SilentlyContinue
        Start-Sleep -Milliseconds 500
    }
    throw "The running copy of Silvan Eye World could not be stopped. Restart the computer and run setup again."
}

try {
    switch ($Do) {
        "FindOld" {
            # where the earlier version lives: its start-up task knows, or it is running, or the folder the guide named
            $places = @()
            $task = Find-Task
            if ($task) { $places += Split-Path -Parent ($task.Actions[0].Execute.Trim('"')) }
            $places += @(Get-Process -Name "OptiFlow" -ErrorAction SilentlyContinue | Where-Object { $_.Path } |
                         ForEach-Object { Split-Path -Parent $_.Path })
            $places += "$env:SystemDrive\SilvanEyeWorld"
            $found = $places | Where-Object { $_ -and (Test-Path (Join-Path $_ "data\*.db")) } | Select-Object -First 1
            Tell "$found"
        }
        "Stop" {
            Stop-Background
            $other = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
            if ($other) {
                $who = (Get-Process -Id $other.OwningProcess -ErrorAction SilentlyContinue).ProcessName
                throw "Another program ($who) is using port $port, which Silvan Eye World needs. Close it and run setup again."
            }
        }
        "StartOld" {
            if (Find-Task) { Start-ScheduledTask -TaskName $name }
        }
        "Register" {
            $action = New-ScheduledTaskAction -Execute $Exe -WorkingDirectory (Split-Path -Parent $Exe) `
                -Argument "--supervise --home `"$Data`" --port $port --no-browser"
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

            # the shops and phones reach this computer on this port
            Remove-NetFirewallRule -Name $name -ErrorAction SilentlyContinue
            New-NetFirewallRule -Name $name -DisplayName "Silvan Eye World" -Direction Inbound -Action Allow `
                -Protocol TCP -LocalPort $port -Program $Exe -Profile Any | Out-Null

            Start-ScheduledTask -TaskName $name
            $until = (Get-Date).AddMinutes(3)
            while (-not (Test-Answers)) {
                if ((Get-Date) -gt $until) {
                    throw "Silvan Eye World was installed but did not start. Restart the computer. If it still does not open, the log is in $Data\logs."
                }
                Start-Sleep -Seconds 1
            }
        }
        "Remove" {
            Stop-Background
            if (Find-Task) { Unregister-ScheduledTask -TaskName $name -Confirm:$false }
            Remove-NetFirewallRule -Name $name -ErrorAction SilentlyContinue
        }
    }
    exit 0
}
catch {
    Tell $_.Exception.Message
    exit 1
}
