@echo off
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" goto VENV
where py >nul 2>nul
if errorlevel 1 goto SYSTEM
py -3.11 app.py
goto END
:VENV
".venv\Scripts\python.exe" app.py
goto END
:SYSTEM
python app.py
:END
