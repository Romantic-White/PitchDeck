@echo off
cd /d "%~dp0"

set "PY=%~dp0.venv\Scripts\python.exe"
set "PYI=%~dp0.venv\Scripts\pyinstaller.exe"

if not exist "%PY%" (
    echo [ERROR] Virtual environment not found: .venv
    pause
    exit /b 1
)

if not exist "%PYI%" (
    echo [INFO] Installing PyInstaller...
    "%PY%" -m pip install -q pyinstaller
    if errorlevel 1 (
        echo [ERROR] Failed to install PyInstaller.
        pause
        exit /b 1
    )
)

echo [INFO] Building standalone PitchDeck package...
"%PYI%" --clean --noconfirm "%~dp0iems.spec"
if errorlevel 1 (
    echo [ERROR] PyInstaller build failed.
    pause
    exit /b 1
)

echo [INFO] Creating portable zip archive...
powershell -NoProfile -Command "if (Test-Path 'dist\PitchDeck-Windows-x64.zip') { Remove-Item 'dist\PitchDeck-Windows-x64.zip' -Force }; Compress-Archive -Path 'dist\PitchDeck' -DestinationPath 'dist\PitchDeck-Windows-x64.zip' -CompressionLevel Optimal"
if errorlevel 1 (
    echo [ERROR] Failed to create zip archive.
    pause
    exit /b 1
)

echo [DONE] Release folder : dist\PitchDeck\PitchDeck.exe
echo [DONE] Release archive: dist\PitchDeck-Windows-x64.zip
exit /b 0
