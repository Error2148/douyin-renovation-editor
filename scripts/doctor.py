"""Offline installation check. Never encode frames or synthesize speech."""

from contextlib import redirect_stdout
from io import BytesIO
import json
import subprocess
import sys


def _encoders():
    import av
    from media import FPS, HEIGHT, RATE, WIDTH

    with av.open(BytesIO(), mode='w', format='mp4') as out:
        video = out.add_stream('libx264', rate=FPS)
        video.width, video.height, video.pix_fmt = WIDTH, HEIGHT, 'yuv420p'
        out.add_stream('aac', rate=RATE).layout = 'stereo'
        out.start_encoding()


def _font():
    import picture

    font = picture._font(32)
    # A Latin-only font can render a visible but identical box for every Hanzi.
    masks = [font.getmask(char) for char in '厨房']
    if not all(mask.getbbox() for mask in masks) or bytes(masks[0]) == bytes(masks[1]):
        raise ValueError('无法显示“厨房”，请更换 assets/font.ttf 为可用的中文字体')


def _models():
    stage = '语音识别（asr）'
    try:
        print(stage, flush=True)
        import listen
        listen._engine().create_stream()

        stage = '旧项目配音（Melo）'
        print(stage, flush=True)
        import voice
        rules, _ = voice._model_files()
        if voice._engine(rules).sample_rate <= 0:
            raise ValueError('模型采样率无效')
    except (ImportError, OSError, RuntimeError, ValueError) as exc:
        print(f'{stage}：{exc}')
        return 1
    print('OK')
    return 0


def _check_models():
    # Native model loaders can terminate the process before Python can catch an error.
    result = subprocess.run([sys.executable, '-B', '-X', 'utf8', __file__, '--models'],
                            capture_output=True, encoding='utf-8', errors='replace')
    lines = result.stdout.strip().splitlines()
    if result.returncode or not lines or lines[-1] != 'OK':
        detail = lines[-1] if lines else '模型加载进程未启动'
        raise ValueError(f'{detail[:240]}，请检查完整模型和运行库')


def _catalog():
    import catalog
    from media import ROOT

    works = json.loads((ROOT / 'assets' / 'works.json').read_text(encoding='utf-8-sig'))
    if not isinstance(works, dict) or not all(isinstance(tags, str) and tags.strip() for tags in works.values()):
        raise ValueError('assets/works.json 作品主题格式错误')
    for number in catalog._GUIDES:
        if number not in works:
            raise ValueError(f'assets/works.json 缺少参考作品 {number}')
    with redirect_stdout(None):
        catalog.find(ROOT / '小情工作区' / '账号旧作', '厨房 量房')
    return len(works)


def main():
    stage = 'MP4 编码器（libx264、aac）'
    try:
        _encoders()
        stage = '中文字体（Pillow）'
        _font()
        stage = '离线模型'
        _check_models()
        stage = '账号旧作检索'
        count = _catalog()
    except (ImportError, OSError, RuntimeError, ValueError, TypeError, KeyError) as exc:
        print(f'离线自检失败｜{stage}：{exc}', file=sys.stderr)
        return 1
    print(f'离线自检通过｜libx264、aac 编码器已打开，中文字体可用，识别和旧项目 Melo 模型已加载，旧作目录已检索（{count} 条）。')
    print('新片配音只用纯曼波直读，不含在基础自检中。首次使用请在安装目录运行「启用纯曼波.cmd」。')
    return 0


if __name__ == '__main__':
    sys.exit(_models() if sys.argv[1:] == ['--models'] else main())
