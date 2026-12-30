"""Make a portrait JPEG from an exact source frame and one to three title lines."""

import argparse
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

from media import font_path, resolve
from picture import sample

_WIDTH, _HEIGHT = 1080, 1920
_MARGIN = 76


def _row(text, number, count, highlight):
    if len(text.splitlines()) != 1 or not any(c.isalnum() for c in text):
        raise ValueError(f'封面第 {number} 行须包含文字或数字，每行单独传入，不要内嵌换行')
    # Measure the actual font, including its outline, at twice the output resolution.
    limit = 2 * (_WIDTH - 2 * _MARGIN)
    size = (194, 178, 156)[count - 1] if highlight else (112 if count == 3 else 132)
    while len(text) <= 36 and size >= 96:
        font = ImageFont.truetype(font_path(), 2 * size)
        stroke = round(size * 0.17)
        left, top, right, bottom = font.getbbox(text, stroke_width=stroke)
        width = right - left
        if width <= limit:
            break
        size = min(size - 1, size * limit // width)
    else:
        raise ValueError(f'封面第 {number} 行太长，请缩到约 9 个汉字以内，或拆成多行（最多 3 行）')

    ink = Image.new('RGBA', (width, bottom - top))
    draw = ImageDraw.Draw(ink)
    draw.text((-left, -top), text, font=font, fill='#130F0C', stroke_width=stroke)
    draw.text((-left, -top), text, font=font, fill='#FFDA1D' if highlight else '#FFFEF9',
              stroke_width=round(size * 0.019))
    # Centre on the visible ink, not the advance of a trailing punctuation mark.
    box = ink.getbbox()
    return ink.resize(((box[2] - box[0] + 1) // 2, (box[3] - box[1] + 1) // 2),
                      Image.Resampling.LANCZOS, box=box)


def _title(lines, focus):
    count = len(lines)
    if not 1 <= count <= 3:
        raise ValueError('封面只排 1 至 3 行，一行带空格时请用双引号括起来')
    if focus is None:
        focus = min(2, count)
    if not 1 <= focus <= count:
        raise ValueError(f'封面只有 {count} 行，--focus 请填要标黄的行号，从 1 开始')
    rows = [_row(text.strip(), i, count, i == focus) for i, text in enumerate(lines, 1)]
    gap = 18
    height = sum(row.height for row in rows) + (count - 1) * gap
    if height > _WIDTH - 2 * _MARGIN:
        raise ValueError('标题过高，首页裁方会截字，请减少行数或换用常规中文粗体')
    title = Image.new('RGBA', (max(row.width for row in rows), height))
    y = 0
    for row in rows:
        title.paste(row, ((title.width - row.width) // 2, y))
        y += row.height + gap
    return title


def _compose(frame, title, position, align):
    # Anchor the whole title inside the profile's centre-square crop.
    edge = (_HEIGHT - _WIDTH) // 2 + _MARGIN
    x = {'左': _MARGIN, '中': (_WIDTH - title.width) // 2, '右': _WIDTH - _MARGIN - title.width}[align]
    y = {'上': edge, '中': (_HEIGHT - title.height) // 2, '下': _HEIGHT - edge - title.height}[position]
    # A soft falloff around the lettering keeps the rest of the photograph untouched.
    pad = 64
    mask = Image.new('L', (title.width + 2 * pad, title.height + 2 * pad))
    mask.paste(title.getchannel('A'), (pad, pad))
    shadow = mask.filter(ImageFilter.GaussianBlur(20)).point(lambda v: v * 0.45)
    frame.paste('#110D09', (x - pad, y - pad + 9), shadow)
    frame.paste(title, (x, y), title)


def main(args=None):
    parser = argparse.ArgumentParser(prog='studio.cmd cover', description='从本地实拍取帧，生成 1080×1920 竖版封面')
    parser.add_argument('source', metavar='原片路径')
    parser.add_argument('ms', type=int, metavar='取帧毫秒', help='非负整数，照片填 0')
    parser.add_argument('output', metavar='输出路径.jpg')
    parser.add_argument('lines', nargs='+', metavar='标题行', help='1 至 3 行，每行一个参数')
    parser.add_argument('--focus', type=int, metavar='行号', help='整行标黄，默认第 2 行，单行默认第 1 行')
    parser.add_argument('--position', choices=('上', '中', '下'), default='下', help='中心裁方内的垂直位置，默认下')
    parser.add_argument('--align', choices=('左', '中', '右'), default='中', help='标题整块的水平位置，默认中，块内各行居中')
    opts = parser.parse_args(args)
    try:
        target = Path(opts.output)
        if ('://' in opts.output or opts.output.startswith(('//', '\\\\')) or
                target.suffix.lower() not in ('.jpg', '.jpeg')):
            raise ValueError('封面输出请指定本地 .jpg 路径')
        if target.exists():
            raise ValueError(f'文件已存在，请换一个封面文件名：{target}')
        source = resolve(Path.cwd(), opts.source)
        title = _title(opts.lines, opts.focus)
        frame = sample(source, opts.ms, size=(_WIDTH, _HEIGHT))
        _compose(frame, title, opts.position, opts.align)
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open('xb') as output:
            frame.save(output, format='JPEG', quality=95, subsampling=0)
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    print(f'封面（{frame.width}×{frame.height}，取帧 {opts.ms} ms）：{target.absolute()}')


if __name__ == '__main__':
    main()
