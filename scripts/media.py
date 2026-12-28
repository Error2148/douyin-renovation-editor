"""Shared local media and timeline units. Times in plans are integer milliseconds."""

from dataclasses import dataclass
from functools import cache
import math
import os
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
WIDTH, HEIGHT, FPS, RATE = 720, 1280, 30, 48000
STILLS = {'.jpg', '.jpeg', '.png', '.webp', '.bmp', '.tif', '.tiff', '.avif'}
VIDEO = {'.mp4', '.mov', '.mkv', '.m4v', '.avi', '.webm', '.mts', '.m2ts', '.ts', '.3gp', '.mxf'}


def work_id(name: str) -> str | None:
    match = re.search(r'(?<![0-9])[0-9]{19}(?![0-9])', name)
    return match[0] if match else None


def video_id(path: Path) -> str | None:
    # Some exports put the work number on the enclosing directory instead.
    return work_id(path.name) or work_id(path.parent.name)


def prepare_workspace(workspace: Path):
    for name in ('本次素材', '账号旧作', '授权素材', '项目'):
        (workspace / name).mkdir(parents=True, exist_ok=True)


def media_files(folder: Path, suffixes=STILLS | VIDEO):
    """List source paths only. No codecs, models or media reads during selection."""
    for path in folder.rglob('*'):
        if path.suffix.lower() not in suffixes:
            continue
        if any(n.startswith(('.', '选片', '成片', '剪映交接', '试音')) for n in path.relative_to(folder).parts[:-1]):
            continue
        if path.is_file():
            yield path


@dataclass(frozen=True)
class Shot:
    start: int
    end: int
    offset: int
    path: Path | None
    speed: float
    note: str


def resolve(base, name):
    if not isinstance(name, str) or not name.strip() or '://' in name or name.startswith(('//', '\\\\')):
        raise ValueError(f'需要本地素材文件，不接受网络资源：{name}')
    if name.startswith('@/'):
        root = ROOT / 'assets'
        path = (root / name[2:]).resolve()
        if not path.is_relative_to(root):
            raise ValueError(f'@/ 只用于包内素材：{name}')
    else:
        path = (base / name).resolve()
    if ('previews' in (part.lower() for part in path.parts) or '只限试听' in name or
            re.fullmatch(r'(music|sticker)-\d+\.\w+', path.name, re.I)):
        raise ValueError(f'这是试听或预览资源，请改用有成片使用权的正式文件：{path}')
    if not path.is_file():
        raise ValueError(f'找不到素材：{path}')
    return path


def shots(plan, base):
    items = plan['shots']
    speeds = plan.get('speeds', [1] * len(items))
    if not isinstance(speeds, list) or len(speeds) != len(items):
        raise ValueError('speeds 必须与 shots 一一对应，原速填 1')
    cuts = []
    start = 0
    for i, ((end, name, offset, note), speed) in enumerate(zip(items, speeds), 1):
        if type(speed) not in (int, float) or not math.isfinite(speed) or speed <= 0:
            raise ValueError(f'镜头 {i}：倍速必须是正数')
        if round(start * FPS / 1000) == round(end * FPS / 1000):
            raise ValueError(f'镜头 {i}：不足一个输出帧，请重新安排切点')
        path = None if name == '@bridge' else resolve(base, name)
        cuts.append(Shot(start, end, offset, path, speed, note))
        start = end
    return cuts


@cache
def font_path():
    # Use the recipient's installed font. Do not redistribute proprietary fonts.
    fonts = Path(os.environ.get('WINDIR', 'C:/Windows')) / 'Fonts'
    for path in (ROOT / 'assets' / 'font.ttf', fonts / 'msyhbd.ttc', fonts / 'simhei.ttf',
                 Path('/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc'),
                 Path('/System/Library/Fonts/PingFang.ttc')):
        if path.is_file():
            return str(path)
    raise ValueError('找不到中文字体。请把有使用权的中文粗体字放到技能包 assets/font.ttf')
