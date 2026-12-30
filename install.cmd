@echo off
setlocal DisableDelayedExpansion
chcp 65001 >nul
if exist "%~dp0runtime\python.exe" goto local
if exist "%~dp0runtime\" (
  echo 本地运行环境不完整，请重新解压完整 ZIP。未联网下载。
  exit /b 1
)
echo 当前为源码包，正在从 GitHub Releases 获取 Windows 正式版…
powershell.exe -NoLogo -NoProfile -NonInteractive -ExecutionPolicy RemoteSigned -File "%~dp0scripts\download.ps1" %*
exit /b %errorlevel%

:local
"%~dp0runtime\python.exe" -B -X utf8 "%~dp0scripts\install.py" %*
exit /b %errorlevel%
