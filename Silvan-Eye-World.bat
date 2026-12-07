@echo off
setlocal
cd /d "%~dp0"
if exist "%~dp0runtime\pythonw.exe" (
    start "" "%~dp0runtime\pythonw.exe" "%~dp0launch_app.py"
) else (
    start "" pythonw "%~dp0launch_app.py"
)
