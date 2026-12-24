"""Small contact sheets for a host AI. Never submits media to a service."""

import json
from pathlib import Path

import av
from PIL import Image, ImageDraw, ImageFont

from media import font_path
from picture import STILLS, sample
from prepare import clock

_SUPPORTED = STILLS | {'.mp4', '.mov', '.mkv', '.m4v', '.avi', '.webm', '.mts', '.m2ts', '.ts', '.3gp', '.mxf'}


def media_files(folder: Path):
    """Yield scan candidates without opening or decoding media."""
    for path in folder.rglob('*'):
        if path.suffix.lower() not in _SUPPORTED:
            continue
        if any(n.startswith(('.', '选片', '成片', '剪映交接', '试音')) for n in path.relative_to(folder).parts[:-1]):
            continue
        if path.is_file():
            yield path


def _describe(path):
    if path.suffix.lower() in STILLS:
        with Image.open(path) as im:
            return {'type': 'photo', 'size': im.size, 'audio': False, 'duration_ms': None}
    with av.open(str(path), options={'protocol_whitelist': 'file'}) as src:
        v = next((s for s in src.streams.video if not s.disposition & av.stream.Disposition.attached_pic), None)
        if v is None:
            raise ValueError('缺少视频流')
        seconds = float(v.duration * v.time_base) if v.duration else (src.duration or 0) / av.time_base
        if seconds <= 0:
            raise ValueError('没有可用时长，请先用本地软件转封装')
        return {'type': 'video', 'size': [v.width, v.height], 'audio': bool(src.streams.audio),
                'duration_ms': round(1000 * seconds), 'fps': round(float(v.average_rate or 0), 3)}


def _times(duration, at, step):
    if duration is None:
        return [0]
    if at:
        if any(not 0 <= n < duration for n in at):
            raise ValueError(f'取帧时间不在原片 0–{duration} 毫秒内')
        return sorted(set(at))
    if step:
        return list(range(0, duration, step))
    count = max(3, min(12, (duration + 699) // 700))
    # Sample both ends without assuming that there is a frame at the duration.
    last = max(0, duration - min(150, max(1, duration // 10)))
    return sorted({round(last * i / (count - 1)) for i in range(count)})


class Sheet:
    def __init__(self, folder):
        self.folder = folder
        self.page = 1
        self.slot = 0
        self.face = ImageFont.truetype(font_path(), 15)

    def add(self, image, label):
        if not self.slot:
            self.canvas = Image.new('RGB', (6 * 162, 4 * 314), '#171b23')
        x, y = self.slot % 6 * 162, self.slot // 6 * 314
        self.canvas.paste(image.resize((162, 288), Image.Resampling.BILINEAR), (x, y))
        ImageDraw.Draw(self.canvas).text((x + 5, y + 290), label, fill='white', font=self.face)
        self.slot += 1
        if self.slot == 24:
            self.flush()

    def flush(self):
        if self.slot:
            height = 314 * ((self.slot + 5) // 6)
            self.canvas.crop((0, 0, self.canvas.width, height)).save(self.folder / f'{self.page:03}.jpg', quality=91)
            self.page += 1
            self.slot = 0


def scan(source: Path, stage: Path, at=None, step=None):
    if at and source.is_dir():
        raise ValueError('--at 需要指定一条原片，时间用整数毫秒')
    if step is not None and step <= 0:
        raise ValueError('--step 须为正整数毫秒')
    if source.is_dir():
        root = source
        paths = sorted(media_files(source))
    else:
        root = source.parent
        paths = [source]
    if not paths:
        raise ValueError(f'请将实拍原片放入 {root}，再把这个文件夹交给 AI 或拖到 studio.cmd')
    sheet = Sheet(stage)
    items = []
    for index, path in enumerate(paths, 1):
        name = str(path.relative_to(root))
        try:
            info = _describe(path)
            times = _times(info['duration_ms'], at, step)
            info.update(id=index, file=name, page=sheet.page, times_ms=times)
            for ms in times:
                sheet.add(sample(path, ms), f'{index:03}  {clock(ms)[3:].replace(",", ".")}')
        except (OSError, ValueError, av.FFmpegError) as exc:
            raise ValueError(f'{name}：选片失败：{exc}') from exc
        items.append(info)
    sheet.flush()
    (stage / '素材索引.json').write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding='utf-8')
    audible = sum(item['audio'] for item in items)
    print(f'{len(items)} 份素材，其中 {audible} 份带音轨；{sheet.page - 1} 张选片图。每格下方是素材编号和源时间。')
