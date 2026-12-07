@echo off
REM Start GSC workbench. Default port 8788; pass a port as the first argument to override.
cd /d "%~dp0"
if not exist logs mkdir logs

set PORT=%1
if "%PORT%"=="" set PORT=8788

echo Starting GSC workbench...
echo   URL: http://127.0.0.1:%PORT%/
echo   Log: logs\web.log
echo Close this window to stop the server.
echo.

set PYTHON_EXE=python
if exist "%USERPROFILE%\.workbuddy\binaries\python\versions\3.13.12\python.exe" set PYTHON_EXE=%USERPROFILE%\.workbuddy\binaries\python\versions\3.13.12\python.exe

"%PYTHON_EXE%" -u web\app.py --port %PORT% >> logs\web.log 2>&1
if errorlevel 1 (
  echo.
  echo [START FAILED] Last log lines:
  powershell -NoProfile -Command "Get-Content logs\web.log -Tail 15 -Encoding UTF8"
  pause
)
