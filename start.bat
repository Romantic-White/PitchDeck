@echo off
cd /d "%~dp0"
if exist ".venv\Scripts\pythonw.exe" goto run_pw
if exist ".venv\Scripts\python.exe" goto run_py
echo [PitchDeck] Virtual environment .venv not found. Please run: py -3.12 -m venv .venv
pause
exit /b 1

:run_pw
start "" ".venv\Scripts\pythonw.exe" "%~dp0main.py"
exit /b 0

:run_py
".venv\Scripts\python.exe" "%~dp0main.py"
exit /b %ERRORLEVEL%
