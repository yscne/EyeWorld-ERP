@echo off
rem Right-click and choose "Run as administrator".
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0register-startup.ps1"
pause
