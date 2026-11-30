@echo off
setlocal
if exist "%~dp0runtime\python.exe" goto bundled
where python.exe >nul 2>nul
if errorlevel 1 goto launcher
python.exe "%~dp0agent.py" %*
exit /b %errorlevel%
:bundled
"%~dp0runtime\python.exe" "%~dp0agent.py" %*
exit /b %errorlevel%
:launcher
py.exe -3 "%~dp0agent.py" %*
exit /b %errorlevel%
