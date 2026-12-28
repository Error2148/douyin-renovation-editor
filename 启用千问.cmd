@echo off
setlocal DisableDelayedExpansion
chcp 65001 >nul
pushd "%~dp0" || exit /b 1
set "PY=qwen\runtime\Scripts\python.exe"
set "UV_HTTP_TIMEOUT=200"
set "HF_HUB_DISABLE_TELEMETRY=1"
set "HF_HUB_DOWNLOAD_TIMEOUT=150"
where uv >nul 2>&1
if errorlevel 1 (
  echo 需要 uv 来创建独立的 Python 3.12 环境。请先安装 uv，再双击本文件。
  goto failed
)
if not exist "%PY%" (
  uv venv --python 3.12 qwen\runtime || goto failed
)
uv pip install --python "%PY%" --torch-backend cu128 "torch==2.8.0+cu128" "torchaudio==2.8.0+cu128" "qwen-tts==0.1.1" "numpy<2.4" "praat-parselmouth==0.4.7" || goto failed
"%PY%" -B -X utf8 scripts\qwen_voice.py --download || goto failed
echo 已安装并校验千问 3 TTS 1.7B。生成旁白时使用本机显卡，不上传素材。
popd
if "%~1"=="" pause
exit /b 0

:failed
popd
if "%~1"=="" pause
exit /b 1
