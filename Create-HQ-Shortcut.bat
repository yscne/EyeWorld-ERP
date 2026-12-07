@echo off
setlocal
set "APP_DIR=%~dp0"
if "%APP_DIR:~-1%"=="\" set "APP_DIR=%APP_DIR:~0,-1%"

powershell -NoProfile -ExecutionPolicy Bypass -Command "& { $dir = $env:APP_DIR; $ws = New-Object -ComObject WScript.Shell; $lnkPath = Join-Path ([Environment]::GetFolderPath('Desktop')) 'Silvan Eye World.lnk'; $lnk = $ws.CreateShortcut($lnkPath); $lnk.TargetPath = Join-Path $dir 'runtime\pythonw.exe'; $lnk.Arguments = '\"' + (Join-Path $dir 'launch_app.py') + '\"'; $lnk.WorkingDirectory = $dir; $ico = Join-Path $dir 'optiflow\static\silvan-logo.ico'; if (Test-Path $ico) { $lnk.IconLocation = $ico }; $lnk.Description = 'Silvan Eye World (OptiFlow HQ)'; $lnk.Save(); Write-Host ('Created Desktop shortcut: ' + $lnkPath) }"
pause
