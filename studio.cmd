@echo off
setlocal DisableDelayedExpansion
chcp 65001 >nul
set "PY=%~dp0runtime\python.exe"
if not exist "%PY%" (
  echo 缺少随包运行环境。请从 Releases 下载 Windows x64 完整包，全部解压后再双击 studio.cmd。
  if "%~1"=="" pause
  exit /b 1
)
"%PY%" -B -X utf8 "%~dp0scripts\studio.py" %*
set "STATUS=%ERRORLEVEL%"
if "%~1"=="" pause
exit /b %STATUS%
