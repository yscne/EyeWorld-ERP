@echo off
setlocal
set "HQ_URL=http://100.87.1.30:8001"
if not "%~1"=="" set "HQ_URL=%~1"

for %%P in (
  "%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe"
  "%ProgramFiles%\Microsoft\Edge\Application\msedge.exe"
  "%LocalAppData%\Microsoft\Edge\Application\msedge.exe"
  "%ProgramFiles%\Google\Chrome\Application\chrome.exe"
  "%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe"
  "%LocalAppData%\Google\Chrome\Application\chrome.exe"
) do (
  if exist %%P (
    start "" %%P --app="%HQ_URL%"
    exit /b 0
  )
)

start "" "%HQ_URL%"
