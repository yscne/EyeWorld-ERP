@echo off
setlocal
title OptiFlow - Stop Tailscale Serve

set "TS="
where tailscale >nul 2>&1 && set "TS=tailscale"
if not defined TS if exist "%ProgramFiles%\Tailscale\tailscale.exe" set "TS=%ProgramFiles%\Tailscale\tailscale.exe"
if not defined TS (
    echo [ERROR] Tailscale CLI not found.
    pause
    exit /b 1
)

"%TS%" serve reset
if errorlevel 1 (
    echo [ERROR] Failed to reset Tailscale Serve.
    pause
    exit /b 1
)

echo Tailscale Serve configuration reset.
pause
