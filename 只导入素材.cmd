@echo off
setlocal DisableDelayedExpansion
chcp 65001 >nul
set "STATUS=1"
if not exist "%~dp0runtime\python.exe" (
  echo 请下载 Windows 完整包并全部解压，再双击「只导入素材」。
  goto done
)
"%~dp0runtime\python.exe" -B -X utf8 "%~dp0scripts\install.py" --materials-only
set "STATUS=%ERRORLEVEL%"
:done
if /i not "%~1"=="auto" pause
exit /b %STATUS%
