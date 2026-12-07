@echo off
setlocal
title OptiFlow - Update
cd /d "%~dp0"

where git >nul 2>&1
if errorlevel 1 (
    echo [ERROR] Git is not installed or not in PATH.
    pause
    exit /b 1
)

git rev-parse --is-inside-work-tree >nul 2>&1
if errorlevel 1 (
    echo [ERROR] "%~dp0" is not a Git repository.
    pause
    exit /b 1
)

echo Updating OptiFlow in "%cd%" ...
git pull
if errorlevel 1 (
    echo.
    echo [ERROR] git pull failed. Resolve any local changes or connection issues and try again.
    pause
    exit /b 1
)

echo.
echo Current commit:
git log -1 --oneline
echo.
echo Update complete. If OptiFlow is running, restart it using stop-optiflow.bat and start-optiflow.bat.
pause
