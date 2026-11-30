@echo off
setlocal
set "HQ_URL=http://100.87.1.30:8001"
if not "%~1"=="" set "HQ_URL=%~1"

powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$edge = @('${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe', '${env:ProgramFiles}\Microsoft\Edge\Application\msedge.exe', '${env:ProgramFiles}\Google\Chrome\Application\chrome.exe', '${env:LocalAppData}\Google\Chrome\Application\chrome.exe') | Where-Object { Test-Path $_ } | Select-Object -First 1; " ^
  "if (-not $edge) { Write-Host 'Neither Edge nor Chrome found.'; exit 1 }; " ^
  "$icoDir = Join-Path $env:LocalAppData 'SilvanEyeWorld'; New-Item -ItemType Directory -Force -Path $icoDir | Out-Null; " ^
  "$icoPath = Join-Path $icoDir 'silvan-logo.ico'; " ^
  "try { Invoke-WebRequest -Uri '%HQ_URL%/static/silvan-logo.ico' -OutFile $icoPath -TimeoutSec 5 -UseBasicParsing } catch {}; " ^
  "$ws = New-Object -ComObject WScript.Shell; " ^
  "$lnk = $ws.CreateShortcut([Environment]::GetFolderPath('Desktop') + '\Silvan Eye World.lnk'); " ^
  "$lnk.TargetPath = $edge; " ^
  "$lnk.Arguments = '--app=%HQ_URL%'; " ^
  "if (Test-Path $icoPath) { $lnk.IconLocation = $icoPath }; " ^
  "$lnk.Description = 'Silvan Eye World ERP'; " ^
  "$lnk.Save(); " ^
  "Write-Host 'Created Desktop shortcut: Silvan Eye World'"
pause
