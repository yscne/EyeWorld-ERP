@echo off
setlocal
title OptiFlow - Tailscale Serve
cd /d "%~dp0"

set "PORT=8001"
if not "%~1"=="" set "PORT=%~1"

set "TS="
where tailscale >nul 2>&1 && set "TS=tailscale"
if not defined TS if exist "%ProgramFiles%\Tailscale\tailscale.exe" set "TS=%ProgramFiles%\Tailscale\tailscale.exe"
if not defined TS (
    echo [ERROR] Tailscale CLI not found. Install Tailscale and try again.
    pause
    exit /b 1
)

"%TS%" status >nul 2>&1
if errorlevel 1 (
    echo [ERROR] Tailscale is not connected. Open Tailscale and sign in first, then re-run.
    pause
    exit /b 1
)

powershell -NoProfile -Command "try { $c = New-Object System.Net.Sockets.TcpClient('127.0.0.1', %PORT%); $c.Close(); exit 0 } catch { exit 1 }" >nul 2>&1
if errorlevel 1 (
    if exist "%~dp0start-optiflow.bat" (
        echo OptiFlow is not running on port %PORT%. Starting OptiFlow...
        start "OptiFlow" "%~dp0start-optiflow.bat"
        timeout /t 3 /nobreak >nul
    ) else (
        echo [WARN] Nothing appears to be listening on 127.0.0.1:%PORT% yet.
    )
)

echo Configuring Tailscale Serve for http://127.0.0.1:%PORT% ...
"%TS%" serve --bg %PORT%
if errorlevel 1 (
    echo.
    echo [ERROR] Failed to configure Tailscale Serve.
    pause
    exit /b 1
)

echo.
echo === Tailscale Serve Status ===
"%TS%" serve status
echo.
echo Tailscale IPv4:
"%TS%" ip -4
echo.
echo OptiFlow is now served on your tailnet. Run stop-tailscale.bat to disable.
pause
