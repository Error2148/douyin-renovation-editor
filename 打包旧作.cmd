@echo off
setlocal DisableDelayedExpansion
chcp 65001 >nul
set "PY=%~dp0runtime\python.exe"
if not exist "%PY%" (
  echo 请先将 Windows 完整包全部解压到本机，再打包。
  pause
  exit /b 1
)
echo 正在整理账号旧作。转发前请确认视频和文件名可交给收件人。
"%PY%" -B -X utf8 "%~dp0scripts\studio.py" pack %*
set "STATUS=%ERRORLEVEL%"
pause
exit /b %STATUS%
