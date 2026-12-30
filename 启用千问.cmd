@echo off
setlocal DisableDelayedExpansion
chcp 65001 >nul
set "PY=%~dp0runtime\python.exe"
if not exist "%PY%" (
  echo 缺少随包运行环境。请完整解压 Windows x64 版后重试。
  if "%~1"=="" pause
  exit /b 1
)
"%PY%" -B -X utf8 "%~dp0scripts\ready_voice.py" --qwen
set "STATUS=%ERRORLEVEL%"
if "%~1"=="" pause
exit /b %STATUS%
