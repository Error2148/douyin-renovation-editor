"""Stream phone footage and composite timed text and transparent stickers locally."""

from contextlib import ExitStack, closing
from fractions import Fraction
from functools import lru_cache
from math import ceil
import re
from unicodedata import category

import av
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

from media import FPS, HEIGHT, STILLS, WIDTH, font_path, resolve, shots
from story import reveal_ms
_TIME_BASE = Fraction(1, FPS)
_CENTERS = {'上': 0.23, '中': 0.47, '下': 0.71}
_DIM = [round(i * 0.62) for i in range(256)] * 3
_GOLD, _IVORY, _RED = '#FFDA31', '#FFFCF3', '#EB3524'


def _index(ms):
    return round(ms * FPS / 1000)


def _fit(w, h, size):
    scale = min(size[0] / w, size[1] / h)
    return max(1, round(w * scale)), max(1, round(h * scale))


def _canvas(image, size):
    if image.size == size:
        return image
    # Defocus only a small, aspect-filled copy. The sharp layer always fits in full.
    background = ImageOps.fit(image, (45, 80), method=Image.Resampling.BILINEAR)
    background = background.filter(ImageFilter.GaussianBlur(2)).point(_DIM)
    background = background.resize(size, Image.Resampling.BILINEAR)
    background.paste(image, ((size[0] - image.width) // 2, (size[1] - image.height) // 2))
    return background


def _orient(frame, stream, size=(WIDTH, HEIGHT)):
    # DISPLAYMATRIX uses counterclockwise degrees; legacy rotate tags use clockwise.
    angle = (frame.rotation or -float(stream.metadata.get('rotate', 0))) % 360
    if angle not in (0, 90, 180, 270):
        raise ValueError(f'不支持 {angle}° 的旋转信息，请先转正素材')
    w, h = frame.width * (stream.sample_aspect_ratio or 1), frame.height
    if angle in (90, 270):
        h, w = _fit(h, w, size)
    else:
        w, h = _fit(w, h, size)
    image = frame.to_image(width=w, height=h, interpolation='BICUBIC')
    if angle:
        image = image.transpose(Image.Transpose[f'ROTATE_{int(angle)}'])
    return _canvas(image, size)


def _video(path, offset, count, speed, required_end, select, size):
    with av.open(str(path), options={'protocol_whitelist': 'file'}) as container:
        stream = next((s for s in container.streams.video
                       if not s.disposition & av.stream.Disposition.attached_pic), None)
        if stream is None:
            raise ValueError('没有可用的视频轨')
        tick = float(stream.time_base) * 1000
        origin = stream.start_time
        decoded = container.decode(stream)
        current = None
        if origin is None:
            current = next(decoded, None)
            if current is None or current.pts is None:
                raise ValueError('缺少视频起始时间戳')
            origin = current.pts
        if offset:
            container.seek(origin + int(offset / tick), stream=stream, backward=True)
            decoded = container.decode(stream)
            current = None
        if current is None:
            current = next(decoded, None)
        if current is None or current.pts is None:
            raise ValueError(f'无法在源入点 {offset} ms 读取视频帧')
        begin = (current.pts - origin) * tick
        if begin > offset + 1:
            raise ValueError(f'源入点 {offset} ms 早于可解码帧 {begin:.1f} ms')

        # A frame covers [PTS, next PTS), regardless of the nominal frame rate.
        # Decode through the requested out-point even when a fast cut skips frames.
        # Sample edited shots at the centre of each displayed interval. Rounding
        # cut times changes the tick count: preserve both source endpoints, not
        # a left-edge phase that repeats the first frame of every slight slowdown.
        # A point lookup (thumbnail, cover) still means the exact requested PTS.
        step = (required_end - offset) / count if required_end is not None else 1000 * speed / FPS
        first = offset + step / 2 if required_end is not None else offset
        previous_span = 1000 / float(stream.average_rate or stream.guessed_rate or FPS)
        i = 0
        while True:
            following = next(decoded, None)
            if following is not None:
                if following.pts is None or following.pts < current.pts:
                    raise ValueError('视频时间戳缺失或倒退，请先转码')
                end = (following.pts - origin) * tick
                if end > begin:
                    previous_span = end - begin
                # Timestamp rounding only applies to exact point lookups.
                boundary = end - (min(0.5, tick / 2) if required_end is None else 1e-6)
            else:
                span = getattr(current, 'duration', 0)
                end = (current.pts - origin + span) * tick if span else begin + previous_span
                boundary = end - 1e-6
            image = None
            while i < count and first + i * step < boundary:
                # Decode all PTS in order, but convert only the requested preview frames.
                if image is None and (select is None or select(i)):
                    image = _orient(current, stream, size)
                i += 1
                # Only repeated frames need protection against in-place overlays.
                yield image, i < count and first + i * step < boundary
            if i == count and (required_end is None or required_end <= end + 1):
                return
            if following is None:
                needed = offset if required_end is None else required_end
                raise ValueError(f'视频仅到 {end:.1f} ms，需读到 {needed:.1f} ms，请提前入点或缩短镜头')
            current, begin = following, end


def _source(path, offset, count=1, speed=1, required_end=None, select=None, *, size=(WIDTH, HEIGHT)):
    try:
        if path is None:
            # A dedicated @bridge cut also exists in the lettering-free handoff.
            image = Image.new('RGB', size)
        elif path.suffix.lower() in STILLS:
            if offset:
                raise ValueError('照片的源入点应为 0 ms')
            with Image.open(path) as source:
                if getattr(source, 'is_animated', False):
                    raise ValueError('动图请放入 stickers，主画面请用照片或视频')
                ImageOps.exif_transpose(source, in_place=True)
                photo = source if source.mode == 'RGB' else source.convert('RGB')
                fitted = _fit(*photo.size, size)
                if fitted != photo.size:
                    photo = photo.resize(fitted, Image.Resampling.LANCZOS, reducing_gap=3)
                image = _canvas(photo, size)
        else:
            yield from _video(path, offset, count, speed, required_end, select, size)
            return
        for i in range(count):
            yield image, i + 1 < count
    except (av.FFmpegError, OSError, Image.DecompressionBombError, ValueError) as exc:
        raise ValueError(f'读取画面失败（{path}）：{exc}') from exc


def last_sample(path):
    """Return the last decoded image and its actual source position, including VFR clips."""
    with av.open(str(path), options={'protocol_whitelist': 'file'}) as video:
        stream = next(s for s in video.streams.video if not s.disposition & av.stream.Disposition.attached_pic)
        origin = stream.start_time
        if origin is not None and stream.duration:
            video.seek(origin + stream.duration - 1, stream=stream, backward=True)
        last = None
        for frame in video.decode(stream):
            if frame.pts is None:
                raise ValueError('尾帧缺少时间戳')
            if origin is None:
                origin = frame.pts
            last = frame
        if last is None:
            raise ValueError('未解码到视频尾帧')
        ms = (last.pts - origin) * stream.time_base * 1000
        return ceil(ms), _orient(last, stream)


def sample(path, ms, *, size=(WIDTH, HEIGHT)):
    """Sample an oriented RGB frame without overlays, at render size unless specified."""
    if type(ms) is not int or ms < 0:
        raise ValueError('采样点须为非负整数毫秒')
    with closing(_source(path, ms, size=size)) as images:
        return next(images)[0]


@lru_cache(maxsize=6)
def _font(size):
    return ImageFont.truetype(font_path(), size)


def _wrap(text, word, font):
    lines = [s.strip() for s in text.strip().splitlines()]
    if not 1 <= len(lines) <= 2 or any(not any(c.isalnum() for c in s) for s in lines):
        raise ValueError('请排成一至两行，每行都要有文字或数字')
    if word and (not word.strip() or not any(word in s for s in lines)):
        raise ValueError('提色词须完整出现在同一行内')
    if len(lines) == 2:
        return lines
    line = lines[0]
    if font.getlength(line) + font.getlength(word) * 0.2 <= WIDTH * 0.9:
        return lines
    hot = line.find(word)
    choices = []
    for cut in range(1, len(line)):
        if hot < cut < hot + len(word):
            continue
        left, right = line[:cut].rstrip(), line[cut:].lstrip()
        if category(right[0]).startswith('P') and category(right[0]) not in ('Ps', 'Pi'):
            continue
        if category(left[-1]) in ('Ps', 'Pi') or not all(any(c.isalnum() for c in s) for s in (left, right)):
            continue
        if all(c.isascii() and c.isalnum() for c in line[cut - 1:cut + 1]):
            continue
        balance = abs(font.getlength(left) - font.getlength(right))
        if left[-1] in '，。？！、：；,.?!:;' or any(c.isspace() for c in line[cut - 1:cut + 1]):
            balance -= 2 * font.size
        choices.append((balance, left, right))
    return min(choices)[1:] if choices else lines


def _caption(text, word, title):
    if len(text) > 100:
        raise ValueError('单屏文字太长，请拆分')
    size = 68 if title else 56
    lines = _wrap(text, word, _font(size))
    # Split only the first occurrence, keeping all other words white.
    parts = []
    highlight = word
    for line in lines:
        if highlight and highlight in line:
            left, right = line.split(highlight, 1)
            parts.append([(left, False), (highlight, True), (right, False)])
            highlight = ''
        else:
            parts.append([(line, False)])

    stroke = 5
    for normal in range(size, 39, -2):
        fonts = _font(normal), _font(round(normal * 1.2))
        rows = []
        for row in parts:
            runs = [(s, fonts[hot], '#FFE121' if hot else 'white') for s, hot in row if s]
            width = sum(f.getlength(s) for s, f, _ in runs)
            boxes = [f.getbbox(s, anchor='lm', stroke_width=stroke) for s, f, _ in runs]
            top, bottom = min(b[1] for b in boxes), max(b[3] for b in boxes)
            rows.append((runs, width, top, bottom))
        w = round(max(row[1] for row in rows)) + 2 * (stroke + 3)
        h = sum(b - t for _, _, t, b in rows) + (len(rows) - 1) * 6 + 4
        if w <= WIDTH * 0.81 and h <= HEIGHT * 0.15:
            break
    else:
        raise ValueError('文字超出两行安全区，请缩短、调整断句或拆屏')

    patch = Image.new('RGBA', (w, h))
    draw = ImageDraw.Draw(patch)
    y = 0
    for runs, width, top, bottom in rows:
        x = (w - width) / 2
        for s, font, color in runs:
            draw.text((x, y - top + 4), s, font=font, anchor='lm', fill='#100E18B0', stroke_width=stroke)
            draw.text((x, y - top), s, font=font, anchor='lm', fill=color,
                      stroke_width=stroke, stroke_fill='#100E18')
            x += font.getlength(s)
        y += bottom - top + 6
    return patch


def _display(text, word):
    # The script keeps its reading punctuation, but a screen break already marks a pause.
    display = '\n'.join(line.rstrip('，。；、,; ') for line in text.splitlines())
    return display if word in display else text


def _text_layer(text, word, pos, count, title):
    patch = _caption(_display(text, word), word, title)
    center = round(WIDTH * 0.48), round(HEIGHT * _CENTERS[pos])
    # With no word timecodes, place a four-frame pulse near the emphasized phrase.
    stress = min(count - 4, round(count * text.find(word) / len(text))) if word else -4

    def at(i):
        image = patch
        if 0 <= i - stress < 4:
            scale = (1.03, 1.06, 1.04, 1.015)[i - stress]
            image = patch.resize((round(patch.width * scale), round(patch.height * scale)),
                                 Image.Resampling.BICUBIC)
        return image, (center[0] - image.width // 2, center[1] - image.height // 2)
    return at


def _stack_ink(text, word, kind, row):
    text = _display(text, word).strip()
    if len(text) > 100 or len(text.splitlines()) != 1 or not any(c.isalnum() for c in text):
        raise ValueError('叠字每句只占一行，请拆成有文字或数字的短句')
    if word and (not word.strip() or word not in text):
        raise ValueError('提色词须完整出现在同一行内')

    # Size from the ink bounds, including the outline. Never squeeze a long line.
    size = 82 if kind == 'needs' and row == 0 else 68
    limit = round(WIDTH * 0.83)
    while size >= 48:
        font = _font(2 * size)
        stroke = round(size * 0.18)
        left, top, right, bottom = font.getbbox(text, stroke_width=stroke)
        w, h = (right - left + 5) // 2, (bottom - top + 5) // 2
        if w <= limit:
            break
        size = min(size - 1, size * limit // w)
    else:
        raise ValueError('叠字超出单行安全区，请缩短或拆成相邻两句')

    main, accent = _IVORY, _GOLD
    if kind == 'bridge':
        if row and not word:
            main = _GOLD
    elif any(c.isdigit() for c in word):
        accent = _RED
    elif not word and (row == 0 or (kind == 'needs' and row % 2 == 0)):
        main = _GOLD

    # Outline and faces at 2x, then downsample once, before any type-on animation.
    ink = Image.new('RGBA', (2 * w, 2 * h))
    draw = ImageDraw.Draw(ink)
    x, y = 2 - left, 2 - top
    draw.text((x, y), text, font=font, fill='#100D0A', stroke_width=stroke)
    draw.text((x, y), text, font=font, fill=main, stroke_width=1)
    if word:
        hot = x + font.getlength(text[:text.index(word)])
        draw.text((hot, y), word, font=font, fill=accent, stroke_width=3 if accent == _RED else 1,
                  stroke_fill=_IVORY if accent == _RED else accent)
    patch = ink.resize((w, h), Image.Resampling.LANCZOS)
    edges = []
    if kind == 'opening':
        # Keep decimals and Latin words intact; pauses travel with the previous glyph.
        for match in re.finditer(r'(?:[A-Za-z0-9]+(?:\.\d+)?|\w)\W*', text):
            if match.end() < len(text):
                edges.append(round((x + font.getlength(text[:match.end()])) / 2))
    return patch, edges, size


def _stack_layer(text, word, count, kind, row, rows):
    patch, edges, size = _stack_ink(text, word, kind, row)
    # Reserve the final positions from the first frame; older lines never reflow.
    cx, cy = 0.48, 0.47
    pitch = min(0.126, 0.48 / max(1, rows - 1))
    if kind == 'bridge':
        cx, cy, pitch = 0.50, 0.49, 0.092
    elif kind == 'needs':
        cx = 0.36 if not row else (0.55 if row % 2 else 0.42)
    x = max(round(WIDTH * 0.06), min(round(WIDTH * 0.90) - patch.width,
                                    round(WIDTH * cx) - patch.width // 2))
    y = round(HEIGHT * (cy + (row - (rows - 1) / 2) * pitch)) - patch.height // 2
    # The last line disappears on the next cut: leave it readable as a whole.
    typing = min(5 * len(edges), count * 2 // 3, max(0, count - FPS // 2) if row == rows - 1 else count)

    @lru_cache(maxsize=1)
    def prefix(step):
        if step == len(edges):
            return patch
        edge = edges[step]
        bar = max(6, size // 7)
        image = patch.crop((0, 0, edge + bar, patch.height))
        draw = ImageDraw.Draw(image)
        draw.rectangle((edge, 0, image.width, image.height), fill=(0, 0, 0, 0))
        inset = max(1, (image.height - size) // 2)
        draw.rectangle((edge, inset, image.width - 1, image.height - inset - 1),
                       fill=_IVORY, outline='#100D0A')
        return image

    def at(i):
        if i < typing:
            return prefix(i * len(edges) // typing), (x, y)
        rise = (10, 5, 2)[i] if not typing and i < 3 else 0
        return prefix(len(edges)), (x, y + rise)
    return at


def _bridge_line(count):
    # One sweep across the entire card. Keep both lines readable from their own cue.
    width, height = WIDTH // 2, 16
    strip = Image.new('RGBA', (width, height))
    draw = ImageDraw.Draw(strip)
    box = (0, 0, width - 1, height - 1)
    xy = ((WIDTH - width) // 2, round(HEIGHT * 0.36))

    def at(i):
        draw.rounded_rectangle(box, radius=8, fill='#352617', outline=_GOLD, width=2)
        end = 11 + round((width - 16) * (i + 1) / count)
        draw.rounded_rectangle((4, 4, end, 11), radius=4, fill=_GOLD)
        draw.ellipse((end - 7, 4, end, 11), fill=_IVORY)
        return strip, xy
    return at


def _sticker(stack, path, x, y, width):
    try:
        source = stack.enter_context(Image.open(path, formats=('PNG', 'GIF', 'WEBP')))
    except (OSError, Image.DecompressionBombError) as exc:
        raise ValueError(f'贴纸须是可解码的 PNG、GIF 或 WebP：{path}') from exc
    w = round(WIDTH * width)
    h = round(w * source.height / source.width)
    if min(w, h) < 1 or h > HEIGHT:
        raise ValueError(f'贴纸尺寸不适合画布，请调整 width：{path}')
    xy = round(x * WIDTH - w / 2), round(y * HEIGHT - h / 2)
    animated = getattr(source, 'is_animated', False)
    first = int(bool(source.info.get('default_image')))
    deadline = 0
    image = None

    def at(i):
        nonlocal image, deadline
        if image is None or (animated and i * 1000 >= deadline * FPS):
            try:
                while True:
                    try:
                        source.seek(first if image is None and deadline == 0 else source.tell() + 1)
                    except EOFError:
                        source.seek(first)
                    source.load()  # WebP exposes frame duration only after load.
                    delay = source.info.get('duration', 0)
                    deadline += delay if delay > 0 else 100
                    if not animated or i * 1000 < deadline * FPS:
                        break
                image = source.convert('RGBA').resize((w, h), Image.Resampling.LANCZOS)
            except (OSError, EOFError, ValueError) as exc:
                raise ValueError(f'无法读取贴纸帧（{path}）：{exc}') from exc
        return image, xy
    return at


def _window(start, end, total, label):
    if type(start) is not int or type(end) is not int or not 0 <= start < end <= total:
        raise ValueError(f'{label}：起止须是片长内递增的非负整数毫秒')
    first, stop = _index(start), _index(end)
    if first == stop:
        raise ValueError(f'{label}：不足一帧，请延长')
    return first, stop


def _stack_schedule(plan):
    story, cues = plan.get('story', {}), plan['cues']
    groups = []
    if 'opening_end' in story:
        groups.append(('opening', 1, story['opening_end']))
    if 'needs' in story:
        groups.append(('needs', *story['needs']))
    if 'bridge' in story:
        groups.append(('bridge', story['bridge'], len(cues)))

    stacked = {}
    for kind, first, last in groups:
        # Cue ordinals are one-based. Hold across speech gaps, not into the next scene.
        stop = _index(cues[last][0] if last < len(cues) else reveal_ms(plan))
        for n in range(first, last + 1):
            stacked[n] = kind, n - first, last - first + 1, stop
    return stacked


def _layers(plan, base, total, stack):
    stickers, titles = plan.get('stickers', []), plan.get('titles', [])
    if not isinstance(stickers, list) or not isinstance(titles, list):
        raise ValueError('stickers 和 titles 必须是列表')
    layers = []
    for n, spec in enumerate(stickers, 1):
        label = f'贴纸 {n}'
        if not isinstance(spec, dict) or set(spec) != {'path', 'start_ms', 'duration_ms', 'x', 'y', 'width'}:
            raise ValueError(f'{label}：需要 path、start_ms、duration_ms、x、y、width')
        start, duration = spec['start_ms'], spec['duration_ms']
        if type(start) is not int or type(duration) is not int:
            raise ValueError(f'{label}：开始时间和持续时间须为整数毫秒')
        first, stop = _window(start, start + duration, total, label)
        if any(type(spec[k]) not in (int, float) or not 0 <= spec[k] <= 1 for k in ('x', 'y', 'width')):
            raise ValueError(f'{label}：x、y 和 width 应使用 0 到 1 之间的比例')
        path = resolve(base, spec['path'])
        layers.append((first, stop, _sticker(stack, path, spec['x'], spec['y'], spec['width'])))

    # A clean handoff keeps the story for source checks but has no caption rows.
    stacked = _stack_schedule(plan) if plan['cues'] else {}
    occupied = {p: [] for p in _CENTERS}
    layout = plan.get('layout')
    for title, entries in ((False, plan['cues']), (True, titles)):
        for n, row in enumerate(entries, 1):
            label = f'标题 {n}' if title else f'字幕 {n}'
            if title:
                if not isinstance(row, list) or len(row) != 5:
                    raise ValueError(f'{label}：需要 [开始毫秒, 结束毫秒, 位置, 文字, 提色词]')
                start, end, pos, text, word = row
            else:
                start, end, _, text = row
                pos, word = layout[n - 1] if layout is not None else ('下', '')
            first, stop = _window(start, end, total, label)
            if not isinstance(pos, str) or pos not in _CENTERS or not isinstance(text, str) or not text.strip() or not isinstance(word, str):
                raise ValueError(f'{label}：需要上、中或下区，非空文字和字符串提色词')
            group = None if title else stacked.get(n)
            if group is None:
                for a, b, other in occupied[pos]:
                    if a < stop and first < b:
                        raise ValueError(f'{label} 与{other}同时占用{pos}区，请错开')
                occupied[pos].append((first, stop, label))
            try:
                if group is None:
                    layer = _text_layer(text, word, pos, stop - first, title)
                else:
                    kind, row, rows, hold = group
                    layer = _stack_layer(text, word, stop - first, kind, row, rows)
                    stop = hold
                    if kind == 'bridge' and row == 0:
                        layers.append((first, stop, _bridge_line(stop - first)))
            except ValueError as exc:
                raise ValueError(f'{label}：{exc}') from exc
            layers.append((first, stop, layer))
    return layers


def _boxes(plan, field):
    """Regions are specified on the oriented output, not on the phone sensor."""
    rows = plan.get(field, [])
    if not isinstance(rows, list):
        raise ValueError(f'{field} 应为画面区域列表')
    for row in rows:
        if not isinstance(row, list) or len(row) != 5:
            raise ValueError(f'{field} 每项为 [镜号,左,上,右,下]')
        n, x1, y1, x2, y2 = row
        if type(n) is not int or not 1 <= n <= len(plan['shots']) or plan['shots'][n - 1][1] == '@bridge':
            raise ValueError(f'{field} 遮挡框镜号无效：{n}')
        if (any(type(v) not in (int, float) for v in row[1:]) or
                not (0 <= x1 < x2 <= 1 and 0 <= y1 < y2 <= 1)):
            raise ValueError(f'{field} 遮挡框请填画面左上和右下坐标，范围 0 到 1')
        yield n, (int(x1 * WIDTH), int(y1 * HEIGHT), ceil(x2 * WIDTH), ceil(y2 * HEIGHT))


def _privacy(plan):
    """Shot-relative rectangles survive retiming and stay on caption-free handoffs."""
    areas = {}
    for n, (l, t, r, b) in _boxes(plan, 'masks'):
        # Only the outside margin may blend with the source. Keep the requested
        # rectangle fully concealed, including its corners and the frame boundary.
        x, y = max(0, l - 32), max(0, t - 32)
        box = x, y, min(WIDTH, r + 32), min(HEIGHT, b + 32)
        alpha = Image.new('L', (box[2] - x, box[3] - y))
        alpha.paste(255, (l - x - 12, t - y - 12, r - x + 12, b - y + 12))
        alpha = alpha.filter(ImageFilter.GaussianBlur(8))
        alpha.paste(255, (l - x, t - y, r - x, b - y))
        areas.setdefault(n, []).append((box, alpha))
    return areas


def _defocus_screen(canvas, box):
    """Suppress distracting content inside a dark bezel on a light wall, not private data."""
    import numpy as np

    x, y, _, floor = box
    gray = np.asarray(canvas.crop(box).convert('L'))
    h, w = gray.shape
    # Look inward from the two strips of wall. A panning screen can enter
    # from either side; the top and bottom must still be straight in perspective.
    dark = gray < np.minimum(gray[0], gray[-1]) // 3
    top = dark.argmax(axis=0)
    bottom = h - 1 - dark[::-1].argmax(axis=0)
    valid = (top > 0) & (top < h * 3 // 8)
    valid[1:] &= np.abs(np.diff(top)) <= 2
    runs = np.flatnonzero(np.diff(valid, prepend=False, append=False)).reshape(-1, 2)
    for a, b in sorted(runs, key=lambda run: run[0] - run[1]):
        width = int(b - a)
        if width < max(16, h // 10):
            break
        if a and b < w and width < h // 3:
            continue
        u = np.arange(width)
        hi, lo = top[a:b], bottom[a:b]
        keep = (lo > h * 5 // 8) & (lo < h - 1)
        if keep.sum() < width * .8:
            continue
        k, q = np.polyfit(u, hi, 1)
        m, z = np.polyfit(u[keep], lo[keep], 1)
        errors = np.abs(lo - m * u - z)
        if (max(abs(k), abs(m)) > .6 or np.median(np.abs(hi - k * u - q)) > 1.8
                or np.median(errors) > 2.9):
            continue
        # Refit without small foreground interruptions along the lower rim.
        good = errors < 4
        m, z = np.polyfit(u[good], lo[good], 1)
        l = x + int(a) + (3 if a else 0)
        r = x + int(b) - (3 if b < w else 0)
        t0, t1 = y + round(q) + 4, y + round(k * width + q) + 4
        b0, b1 = y + round(z) - 4, y + round(m * width + z) - 4
        upper, lower = min(t0, t1), max(b0, b1)
        if not y <= upper <= max(t0, t1) < min(b0, b1) <= lower < floor:
            continue
        alpha = Image.new('L', (r - l, lower - upper + 1))
        ImageDraw.Draw(alpha).polygon([(0, t0 - upper), (alpha.width - 1, t1 - upper),
                                      (alpha.width - 1, b1 - upper), (0, b0 - upper)], fill=255)
        # Pool screen colours, never the surrounding wall or the room.
        colour = canvas.resize((3, 2), Image.Resampling.BOX, box=(l, max(t0, t1), r, min(b0, b1)))
        canvas.paste(colour.resize(alpha.size, Image.Resampling.BILINEAR), (l, upper),
                     alpha.filter(ImageFilter.GaussianBlur(1.5)))
        return True
    return False


def _photo_moves(plan, cuts):
    rows = plan.get('photo_moves', [])
    if not isinstance(rows, list):
        raise ValueError('photo_moves 应为照片取景列表')
    moves = {}
    for row in rows:
        if not isinstance(row, list) or len(row) != 4:
            raise ValueError('photo_moves 每项为 [镜号,推或退,横向焦点,纵向焦点]')
        n, direction, x, y = row
        if type(n) is not int or not 1 <= n <= len(cuts):
            raise ValueError(f'photo_moves 镜号无效：{n}')
        path = cuts[n - 1].path
        if not path or path.suffix.lower() not in STILLS:
            raise ValueError(f'第 {n} 镜不是照片，不能指定 photo_moves')
        if n in moves or direction not in ('推', '退'):
            raise ValueError(f'第 {n} 镜只能指定一次照片轻推或拉退，方向写「推」或「退」')
        if any(type(v) not in (int, float) or not 0 <= v <= 1 for v in (x, y)):
            raise ValueError('照片焦点应为成片画幅内 0 到 1 的比例')
        moves[n] = direction, x, y
    return moves


def _reframe(image, move, tick, count):
    """Subpixel crop from the same unlettered canvas on every tick, never the preceding frame."""
    direction, x, y = move
    t = tick / (count - 1)
    if direction == '退':
        t = 1 - t
    # Ease to a crop retaining 92% of each dimension. The chosen point stays put.
    fraction = .08 * t * t * (3 - 2 * t)
    dx, dy = WIDTH * fraction, HEIGHT * fraction
    box = x * dx, y * dy, WIDTH - (1 - x) * dx, HEIGHT - (1 - y) * dy
    return image.resize(image.size, Image.Resampling.BICUBIC, box=box)


def composites(plan, base, *, sample_points=None, motion=None, before_layers=None, on_reuse=None):
    """Use the same source clock and animated overlays for proof sheets and export."""
    cuts = shots(plan, base)
    reuse = motion.reuse if motion is not None else on_reuse
    masks = _privacy(plan)
    moves = _photo_moves(plan, cuts)
    screens = {}
    for n, box in _boxes(plan, 'screens'):
        if n in screens:
            raise ValueError(f'screens 第 {n} 镜只能指定一块屏幕')
        screens[n] = box
    with ExitStack() as stack:
        layers = _layers(plan, base, cuts[-1].end, stack)
        points = sample_points(layers) if sample_points is not None else None
        for n, cut in enumerate(cuts, 1):
            first, stop = _window(cut.start, cut.end, cuts[-1].end, f'镜头 {n}')
            areas = masks.get(n)
            move = moves.get(n)
            screen = screens.get(n)
            treated = 0
            required_end = cut.offset + (cut.end - cut.start) * cut.speed
            select = None if points is None else lambda j: first + j in points
            video = cut.path is not None and cut.path.suffix.lower() not in STILLS
            # Allow the one-tick difference from rounding the two cut boundaries.
            # A slow high-rate take can still supply a fresh picture on every tick.
            stretched = ('story' in plan and cut.speed < 1 and
                         stop - first > _index(required_end - cut.offset) + 1)
            repeated = False
            with closing(_source(cut.path, cut.offset, stop - first, cut.speed, required_end, select)) as images:
                for i, (canvas, shared) in enumerate(images, first):
                    # Even unpainted preview ticks have a real PTS. Do not subsample cadence.
                    if shared and video:
                        if stretched and repeated:
                            span = round(required_end - cut.offset)
                            raise ValueError(f'故事第 {n} 镜把 {span} ms 实拍拉到 {cut.end - cut.start} ms，'
                                             f'第 {i + 1} 帧已再次复用源帧。按原速缩回本镜、换更长的实拍或缩稿，'
                                             '不要放慢走拍凑时长')
                        repeated = True
                        if reuse is not None:
                            reuse(n, i + 1)
                    if points is not None and i not in points:
                        continue
                    if shared and (areas or screen):
                        canvas = canvas.copy()
                        shared = False
                    if screen:
                        treated += _defocus_screen(canvas, screen)
                    if areas:
                        for box, alpha in areas:
                            small = canvas.resize((max(1, alpha.width // 24), max(1, alpha.height // 24)),
                                                  Image.Resampling.BOX, box=box)
                            canvas.paste(small.resize(alpha.size, Image.Resampling.BILINEAR), box, alpha)
                    # Reframe after privacy so masks move with the subject, before fixed text.
                    if move and stop - first > 1:
                        canvas = _reframe(canvas, move, i - first, stop - first)
                        shared = False
                    if before_layers is not None:
                        before_layers(n, i, canvas)
                    if motion is not None:
                        motion.push(canvas, i)
                    for start, end, layer in layers:
                        if start <= i < end:
                            if shared:
                                canvas = canvas.copy()
                                shared = False
                            image, xy = layer(i - start)
                            canvas.paste(image, xy, image)
                    yield i, canvas
            if screen and points is None:
                if not treated:
                    raise ValueError(f'第 {n} 镜未找到清晰的深色屏框，检查范围或改用干净取段')
                print(f'第 {n} 镜｜屏内柔化 {treated}/{stop - first} 帧。逐帧确认只动了屏内，'
                      '检查出入画和漏处理；它不能用来遮挡隐私。')


def frames(plan, base, *, motion=None):
    """Yield one 720x1280 yuv420p frame per rounded timeline tick."""
    converter = av.video.reformatter.VideoReformatter()
    with closing(composites(plan, base, motion=motion)) as images:
        for i, canvas in images:
            output = converter.reformat(av.VideoFrame.from_image(canvas), format='yuv420p')
            output.pts = i
            output.time_base = _TIME_BASE
            yield output
