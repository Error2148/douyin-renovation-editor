@echo off
setlocal DisableDelayedExpansion
chcp 65001 >nul
pushd "%~dp0" || exit /b 1
set "PY=mambo\runtime\Scripts\python.exe"
set "UV_HTTP_TIMEOUT=200"
where uv >nul 2>&1
if errorlevel 1 (
  echo 需要 uv 创建独立的 Python 3.12 环境。请先安装 uv，再双击本文件。
  goto failed
)
if not exist "qwen\runtime\Scripts\python.exe" goto guide
if not exist "qwen\model\model.safetensors" goto guide
if exist "qwen\model\speech_tokenizer\model.safetensors" goto acoustic
:guide
call "启用千问.cmd" auto || goto failed
:acoustic
if not exist "%PY%" (
  uv venv --python 3.12 mambo\runtime || goto failed
)
uv pip install --python "%PY%" --torch-backend cu128 -r scripts\mambo-requirements.txt || goto failed
"%PY%" -B -X utf8 scripts\mambo_assets.py || goto failed
echo 曼波中文已启用：千问整段引读、曼波样音引导音色。仅供本地试音，未更改默认声线。
popd
if "%~1"=="" pause
exit /b 0

:failed
popd
if "%~1"=="" pause
exit /b 1
