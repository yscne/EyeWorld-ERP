@echo off
setlocal
set "HQ_URL=http://100.87.1.30:8001"
if not "%~1"=="" set "HQ_URL=%~1"

powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$edge = @('${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe', '${env:ProgramFiles}\Microsoft\Edge\Application\msedge.exe', '${env:ProgramFiles}\Google\Chrome\Application\chrome.exe') | Where-Object { Test-Path $_ } | Select-Object -First 1; " ^
  "if (-not $edge) { Write-Host 'Neither Edge nor Chrome found.'; exit 1 }; " ^
  "$ws = New-Object -ComObject WScript.Shell; " ^
  "$lnk = $ws.CreateShortcut([Environment]::GetFolderPath('Desktop') + '\Silvan Eye World.lnk'); " ^
  "$lnk.TargetPath = $edge; " ^
  "$lnk.Arguments = '--app=%HQ_URL%'; " ^
  "$lnk.Description = 'Silvan Eye World ERP'; " ^
  "$lnk.Save(); " ^
  "Write-Host 'Created Desktop shortcut: Silvan Eye World'"
pause
