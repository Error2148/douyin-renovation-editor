@echo off
setlocal DisableDelayedExpansion
chcp 65001 >nul
pushd "%~dp0" || exit /b 1
if "%~1"=="" (
  call :setup
) else (
  call :setup >nul 2>&1
)
set "STATUS=%errorlevel%"
popd
if "%~1"=="" pause
exit /b %STATUS%

:setup
set "PY=mambo\runtime\Scripts\python.exe"
set "UV_HTTP_TIMEOUT=200"
where uv >nul 2>&1
if errorlevel 1 (
  echo 需要 uv 创建独立的 Python 3.12 环境。请先安装 uv，再双击本文件。
  exit /b 1
)
if not exist "%PY%" (
  uv venv --python 3.12 mambo\runtime || exit /b 1
)
uv pip install --python "%PY%" --torch-backend cu128 -r scripts\mambo-pure-requirements.txt || exit /b 1
"%PY%" -B -X utf8 scripts\mambo_assets.py --pure || exit /b 1
echo 纯曼波中文已启用：GPT-SoVITS v2 原版直读。未更改默认声线。
exit /b 0
