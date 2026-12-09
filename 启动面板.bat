@echo off
REM ==========================================================
REM  GSC 工作台控制面板 - 双击启动（无黑窗）
REM  1) 有打包好的 GSC工作台.exe 就直接用它
REM  2) 否则找一个带 tkinter 的 Python，用 pythonw 拉起 launcher.py
REM ==========================================================
setlocal
cd /d "%~dp0"

if exist "%~dp0GSC工作台.exe" (
  start "" "%~dp0GSC工作台.exe" %*
  exit /b 0
)

set "RUNNER="
call :try "py -3.14"
call :try "py -3.13"
call :try "py -3"
call :try "%USERPROFILE%\.workbuddy\binaries\python\versions\3.13.12\python.exe"
call :try "C:/Python/Python314/python.exe"
call :try "python"

if not defined RUNNER (
  echo [错误] 没找到 GSC工作台.exe，也没找到带 tkinter 的 Python。
  echo        可安装 Python 3.11 以上版本（安装时勾选 tcl/tk），
  echo        或执行 python build_exe.py 打包成 exe 后重试。
  pause
  exit /b 1
)

REM 取该解释器旁边的 pythonw.exe（启动时不弹控制台窗口）
%RUNNER% -c "import sys,os,pathlib;pathlib.Path('.pyw.tmp').write_text(os.path.join(os.path.dirname(sys.executable),'pythonw.exe'),encoding='utf-8')" >nul 2>&1
set "PYW="
if exist ".pyw.tmp" set /p PYW=<.pyw.tmp
del /q ".pyw.tmp" >nul 2>&1
if not defined PYW set "PYW=pythonw"

start "" "%PYW%" "%~dp0launcher.py" %*
exit /b 0

:try
if defined RUNNER goto :eof
%~1 -c "import tkinter" >nul 2>&1
if errorlevel 1 goto :eof
set "RUNNER=%~1"
goto :eof
