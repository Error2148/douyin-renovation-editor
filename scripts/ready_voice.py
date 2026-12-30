"""Prepare pure Mambo or optional Qwen speech in separate local Python 3.12 environments."""

import ctypes
from http.client import HTTPException
from importlib.metadata import distributions
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, ZipFile

import mambo_assets as assets

_SCRIPTS = Path(__file__).resolve().parent
_QWEN = _SCRIPTS.parent / 'qwen'
_QWEN_REQUIREMENTS = """torch==2.8.0+cu128
torchaudio==2.8.0+cu128
qwen-tts==0.1.1
transformers==4.57.3
numpy==2.3.5
praat-parselmouth==0.4.7
"""
# Share the private toolchain and wheel cache, never the two sets of installed packages.
_UV = assets.HOME / 'uv'
_UV_ZIP = ('uv-0.14.0-win64.zip',
           'https://github.com/astral-sh/uv/releases/download/0.14.0/uv-x86_64-pc-windows-msvc.zip',
           (15809813, '4599e5fcab7f4eb1c1524c2ead0a95f825971b5d32015cdc22477193b4b7e27f'))


def _uv(tmp, env):
    # Never run an unqualified executable from the current/transfer directory.
    system = shutil.which('uv.exe')
    if system and Path(system).is_absolute():
        result = subprocess.run([system, '--version'], env=env, stdout=subprocess.PIPE, encoding='utf-8')
        version = re.match(r'uv (\d+)\.(\d+)\.(\d+)', result.stdout)
        if not result.returncode and version and tuple(map(int, version.groups())) >= (0, 11, 8):
            return system  # UV_PYTHON_NO_REGISTRY is available from 0.11.8.
        print('现有 uv 无法确认支持隔离注册表，改用本工具私有的 uv。', flush=True)

    # Reuse the same HTTPS redirect allowlist, bounded download and SHA-256 checks as the models.
    # Cache only the pinned archive; execute a freshly extracted uv.exe, not an unchecked old copy.
    assets._CACHE.mkdir(parents=True, exist_ok=True)
    archive = assets._fetch(tmp, *_UV_ZIP)
    exe = tmp / 'uv.exe'
    with ZipFile(archive) as package, package.open('uv.exe') as source, exe.open('xb') as out:
        shutil.copyfileobj(source, out)
    return exe


def _backend(minimum=(7, 5)):
    # Probe the driver in System32, not a DLL or nvidia-smi from the working directory.
    try:
        cuda = ctypes.WinDLL('nvcuda.dll', winmode=0x800)  # LOAD_LIBRARY_SEARCH_SYSTEM32
    except OSError:
        return 'cpu'
    version, device, major, minor = (ctypes.c_int() for _ in range(4))
    if (cuda.cuInit(0) or cuda.cuDriverGetVersion(ctypes.byref(version)) or version.value < 12080
            or cuda.cuDeviceGet(ctypes.byref(device), 0)
            or cuda.cuDeviceComputeCapability(ctypes.byref(major), ctypes.byref(minor), device)
            or (major.value, minor.value) < minimum):
        return 'cpu'
    return 'cu128'


def _requirements(backend, qwen):
    if qwen:
        return _QWEN_REQUIREMENTS
    base = (_SCRIPTS / 'mambo-requirements.txt').read_text(encoding='utf-8-sig')
    pure = (_SCRIPTS / 'mambo-pure-requirements.txt').read_text(encoding='utf-8-sig')
    # Change only the two torch build tags, never the pinned jieba-fast URL or its hash.
    if backend == 'cpu':
        base = re.sub(r'(?m)^(torch(?:audio)?==[0-9.]+)\+cu128$', r'\1+cpu', base)
    return pure.replace('-r mambo-requirements.txt', base)


def _missing_pin(site, qwen):
    # A working installation must not need uv or a network connection, even after moving off PATH.
    def installed(name):
        return next(distributions(name=name, path=[str(site)]), None)

    torch = installed('torch')
    backend = 'cpu' if torch and torch.version.endswith('+cpu') else 'cu128'
    for line in _requirements(backend, qwen).splitlines():
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        if ' @ ' in line:
            name, url = line.split(' @ ', 1)
            package = installed(name)
            if not package or json.loads(package.read_text('direct_url.json') or '{}').get('url') != url.split('#')[0]:
                return name
        else:
            name, pin = line.split('==', 1)
            package = installed(name)
            if not package or package.version != pin:
                return name


def _python_ok(python):
    if not python.is_file():
        return False
    check = ('import sys; from pathlib import Path; '
             'sys.exit(0 if sys.version_info[:2] == (3, 12) and sys.base_prefix != sys.prefix '
             'and Path(sys.prefix).resolve() == Path(sys.argv[1]) else 1)')
    return subprocess.run([python, '-I', '-B', '-c', check, python.parents[1]]).returncode == 0


def _dependencies(qwen):
    venv = (_QWEN if qwen else assets.HOME) / 'runtime'
    python = venv / 'Scripts/python.exe'
    site = venv / 'Lib/site-packages'
    for path in (python, venv / 'pyvenv.cfg', site):
        if path.resolve() != path:
            raise ValueError(f'配音环境指向其他目录：{path}')
    valid = _python_ok(python)
    if valid:
        missing = _missing_pin(site, qwen)
        if not missing:
            return python
        print(f'需补齐或更新配音依赖：{missing}', flush=True)

    # Check before downloading even uv. Existing environments use the actual torch probe instead.
    backend = _backend((8, 0)) if qwen else _backend()
    if qwen and backend == 'cpu':
        raise ValueError('千问需要支持 BF16 的 NVIDIA 显卡（计算能力 8.0 或更高）和支持 CUDA 12.8 的驱动。'
                         '未检测到合适的设备，请检查首个可用显卡及驱动。')
    if not valid:
        print(f'缺少可用的独立 Python 3.12，正在准备：{venv}', flush=True)
    for path in (_UV / 'cache', _UV / 'python', assets._CACHE):
        assets._local(path)

    # Ignore inherited uv defaults such as --system, --clear, other indexes or disabled hashes.
    env = {k: v for k, v in os.environ.items() if not k.startswith('UV_') or k == 'UV_OFFLINE'}
    env.update(UV_NO_CONFIG='1', UV_NO_HF_TOKEN='1', UV_HTTP_TIMEOUT='200',
               UV_CACHE_DIR=str(_UV / 'cache'), UV_PYTHON_INSTALL_DIR=str(_UV / 'python'),
               UV_PYTHON_NO_REGISTRY='1', UV_PYTHON_INSTALL_REGISTRY='0', UV_PYTHON_INSTALL_BIN='0')
    _UV.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=_UV) as folder:
        uv = _uv(Path(folder), env)
        if not valid:
            subprocess.run([uv, 'venv', '--no-project', '--managed-python', '--python', '3.12',
                            '--allow-existing', venv], env=env, check=True)
            if not _python_ok(python):
                raise ValueError(f'未能创建独立的 Python 3.12：{python}')
        print(f'安装{"千问" if qwen else "纯曼波"}依赖（{backend}）。首次下载较大，请稍候…', flush=True)
        subprocess.run([uv, 'pip', 'install', '--python', python, '--torch-backend', backend, '-r', '-'],
                       input=_requirements(backend, qwen).encode('utf-8'), env=env, check=True)
    missing = _missing_pin(site, qwen)
    if missing:
        raise ValueError(f'配音依赖仍缺失或版本不符：{missing}')
    return python


def main(qwen=False):
    python = _dependencies(qwen)
    if qwen:
        print('检查本机千问运行库、显卡和模型，首次需要下载约 4.5 GB 权重…', flush=True)
        env = dict(os.environ, HF_HUB_DISABLE_TELEMETRY='1', HF_HUB_DISABLE_IMPLICIT_TOKEN='1',
                   HF_HUB_DOWNLOAD_TIMEOUT='150', GRADIO_ANALYTICS_ENABLED='False')
        subprocess.run([python, '-I', '-B', '-X', 'utf8', _SCRIPTS / 'qwen_voice.py', '--download'],
                       cwd=_QWEN, env=env, check=True)
        print('本机千问 3 TTS 1.7B 已就绪。指定男声时使用 Ryan，不改变默认纯曼波女声。')
        return

    print('检查纯曼波运行库、引擎和中文模型…', flush=True)
    subprocess.run([python, '-I', '-B', '-X', 'utf8', '-c',
                    'import torch, torchaudio, soundfile, onnxruntime, _jieba_fast_functions_py3'], check=True)
    assets.main(pure=True)
    print('新片默认纯曼波女声已就绪：本机直读，语速 1.08，不使用千问。')


if __name__ == '__main__':
    if sys.argv[1:] not in ([], ['--qwen']):
        sys.exit('用法：runtime\\python.exe -B -X utf8 scripts\\ready_voice.py [--qwen]')
    qwen = sys.argv[1:] == ['--qwen']
    try:
        main(qwen)
    except (OSError, HTTPException, BadZipFile, ValueError, RuntimeError, subprocess.CalledProcessError) as exc:
        name = '千问' if qwen else '纯曼波'
        sys.exit(f'{name}准备失败：{exc}\n未切换音色。请按上方错误处理后，在此目录重新运行「启用{name}.cmd」。')
