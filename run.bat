@echo off
setlocal
cd /d "%~dp0"
title CivicVision - Kalaburagi BDA Project
if exist ".venv\Scripts\python.exe" (
    set "PYTHON=.venv\Scripts\python.exe"
) else (
    echo ERROR: .venv\Scripts\python.exe not found in this folder.
    echo Set up the Python environment first, then double-click run.bat again.
    echo Folder: %CD%
    pause
    exit /b 1
)
"%PYTHON%" "scripts\run_civicvision.py"
if errorlevel 1 (
    echo.
    echo CivicVision could not start. Review the error above.
    pause
)
endlocal
