@echo off
setlocal
cd /d "%~dp0"
if exist "runtime\pythonw.exe" goto bundled
where pythonw.exe >nul 2>nul
if not errorlevel 1 (
    powershell -NoProfile -Command "$ErrorActionPreference = 'Stop'; Start-Process -FilePath pythonw.exe -ArgumentList 'server.py' -WindowStyle Hidden"
) else (
    where pyw.exe >nul 2>nul
    if errorlevel 1 (
        echo Python 3.10 or newer is required. See README.md.
        pause
        exit /b 1
    )
    powershell -NoProfile -Command "$ErrorActionPreference = 'Stop'; Start-Process -FilePath pyw.exe -ArgumentList '-3', 'server.py' -WindowStyle Hidden"
)
goto check
:bundled
powershell -NoProfile -Command "$ErrorActionPreference = 'Stop'; Start-Process -FilePath (Join-Path (Get-Location) 'runtime\pythonw.exe') -ArgumentList 'server.py' -WindowStyle Hidden"
:check
if errorlevel 1 (
    echo Could not start Material Indexer. See work\tool.log if available.
    pause
    exit /b 1
)
exit /b 0
