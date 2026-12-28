@echo off
REM CrateEngine — 1-Click Windows PC Launcher
cd /d "%~dp0"

echo ========================================================
echo   CrateEngine - Music Discovery ^& Sonic DNA Studio
echo ========================================================

set PY_CMD=
where py >nul 2>nul
if %ERRORLEVEL% EQU 0 (
    set PY_CMD=py -3
) else (
    where python >nul 2>nul
    if %ERRORLEVEL% EQU 0 (
        set PY_CMD=python
    )
)

if "%PY_CMD%"=="" (
    echo [ERROR] Python 3 was not found on this PC.
    echo Please install Python 3.10+ from https://www.python.org/downloads/windows/
    echo ^(Check "Add python.exe to PATH" during installation^) and double-click Start-Windows.bat again.
    pause
    exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
    echo [Setup] First-time setup: creating local Python environment ^(.venv^)...
    %PY_CMD% -m venv .venv
    if %ERRORLEVEL% NEQ 0 (
        echo [ERROR] Failed to create virtual environment.
        pause
        exit /b 1
    )
    echo [Setup] Installing audio DSP ^& discovery packages ^(numpy, scipy, miniaudio, yt-dlp, certifi^)...
    ".venv\Scripts\python.exe" -m pip install --upgrade pip >nul 2>nul
    ".venv\Scripts\pip.exe" install -r requirements.txt
    if %ERRORLEVEL% NEQ 0 (
        echo [ERROR] Package installation failed. Check your internet connection and retry.
        pause
        exit /b 1
    )
    echo [Setup] Complete!
)

".venv\Scripts\python.exe" app.py
pause
