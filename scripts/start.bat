@echo off
REM Start GSC workbench. Default port 8788; pass a port as the first argument to override.
REM This script lives in scripts\; switch to its parent (project root) so web\ and data\ resolve.
cd /d "%~dp0.."
if not exist data\logs mkdir data\logs

set PORT=%1
if "%PORT%"=="" set PORT=8788

echo Starting GSC workbench...
echo   URL: http://127.0.0.1:%PORT%/
echo   Log: data\logs\web.log
echo Close this window to stop the server.
echo.

REM Pick the first interpreter that can import requests + openpyxl (same order
REM as launcher.py), so a refreshed WorkBuddy Python without deps is skipped.
set "PYTHON_EXE="
if defined GSC_PYTHON call :try "%GSC_PYTHON%"
if not defined PYTHON_EXE call :try "%USERPROFILE%\.workbuddy\binaries\python\versions\3.13.12\python.exe"
if not defined PYTHON_EXE call :try "python"
if not defined PYTHON_EXE call :try "C:\Python\Python314\python.exe"

if not defined PYTHON_EXE (
  echo [START FAILED] No Python interpreter with requests + openpyxl found.
  echo   Run: python -m pip install -r requirements.txt
  echo   Or set GSC_PYTHON to a usable python.exe
  pause
  exit /b 1
)

echo   Python: %PYTHON_EXE%
"%PYTHON_EXE%" -u web\app.py --port %PORT% >> data\logs\web.log 2>&1
if errorlevel 1 (
  echo.
  echo [START FAILED] Last log lines:
  powershell -NoProfile -Command "Get-Content data\logs\web.log -Tail 15 -Encoding UTF8"
  pause
)
exit /b 0

:try
if "%~1"=="" exit /b 0
if not exist "%~1" (
  where "%~1" >nul 2>&1 || exit /b 0
)
"%~1" -c "import requests, openpyxl" >nul 2>&1 || exit /b 0
set "PYTHON_EXE=%~1"
exit /b 0
