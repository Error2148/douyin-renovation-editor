@echo off
setlocal DisableDelayedExpansion
chcp 65001 >nul
set "STATUS=1"
if not "%~2"=="" (
  echo 用法：一键安装.cmd [omp、codex、claude、agents 或带引号的技能目录绝对路径]
  goto done
)
set "CLIENT=%~1"
if not defined CLIENT set "CLIENT=omp"
if "%CLIENT:~-1%"=="\" set "CLIENT=%CLIENT%."
echo 星钻修缮小情：先安装基础剪辑工具，再准备本机纯曼波女声。
call "%~dp0install.cmd" "%CLIENT%"
set "STATUS=%ERRORLEVEL%"
if not "%STATUS%"=="0" (
  echo 基础安装未完成，未开始准备纯曼波。
  goto done
)

set "EDITOR=%LOCALAPPDATA%\douyin-renovation-editor"
set "STATUS=1"
pushd "%EDITOR%" || goto voice_failed
echo 正在检查纯曼波。首次需要联网下载运行库和模型，已装好可离线复用。
call ".\启用纯曼波.cmd" auto
set "STATUS=%ERRORLEVEL%"
popd
if not "%STATUS%"=="0" goto voice_failed
echo 一键安装完成。下次直接发给 AI 一两段实拍，说“按我以前的样子剪一条”。
goto done

:voice_failed
echo 基础工具已安装，但默认纯曼波女声未就绪。未切换音色。
echo 请按上方错误处理后重试 "%EDITOR%\启用纯曼波.cmd"。

:done
if "%~1"=="" pause
exit /b %STATUS%
