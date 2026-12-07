@echo off
chcp 65001 >nul
REM 双击启动 GSC 统一工作台（默认 8788 端口）
cd /d "%~dp0"
if not exist logs mkdir logs

echo 正在启动 GSC 统一工作台...
echo   地址: http://127.0.0.1:8788/
echo   日志: logs\web.log
echo 关闭本窗口即停止服务。
echo.

set PYTHON_EXE=python
if exist "%USERPROFILE%\.workbuddy\binaries\python\versions\3.13.12\python.exe" set PYTHON_EXE=%USERPROFILE%\.workbuddy\binaries\python\versions\3.13.12\python.exe

"%PYTHON_EXE%" -u web\app.py --port %1 >> logs\web.log 2>&1
if errorlevel 1 (
  echo.
  echo [启动失败] 日志末尾：
  powershell -NoProfile -Command "Get-Content logs\web.log -Tail 15"
  pause
)
