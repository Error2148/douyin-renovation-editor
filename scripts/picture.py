"""Stream phone footage and composite timed text and transparent stickers locally."""

from contextlib import ExitStack, closing
from fractions import Fraction
from functools import lru_cache
from unicodedata import category

import av
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

from media import FPS, HEIGHT, WIDTH, font_path, resolve, shots


STILLS = {'.jpg', '.jpeg', '.png', '.webp', '.bmp', '.tif', '.tiff', '.avif'}
_TIME_BASE = Fraction(1, FPS)
_CENTERS = {'上': 0.23, '中': 0.47, '下': 0.71}
_DIM = [round(i * 0.62) for i in range(256)] * 3


def _index(ms):
    return round(ms * FPS / 1000)


def _fit(w, h):
    scale = min(WIDTH / w, HEIGHT / h)
    return max(1, round(w * scale)), max(1, round(h * scale))


def _canvas(image):
    if image.size == (WIDTH, HEIGHT):
        return image
    # Defocus only a small, aspect-filled copy. The sharp layer always fits in full.
    background = ImageOps.fit(image, (45, 80), method=Image.Resampling.BILINEAR)
    background = background.filter(ImageFilter.GaussianBlur(2)).point(_DIM)
    background = background.resize((WIDTH, HEIGHT), Image.Resampling.BILINEAR)
    background.paste(image, ((WIDTH - image.width) // 2, (HEIGHT - image.height) // 2))
    return background


def _orient(frame, stream):
    # DISPLAYMATRIX uses counterclockwise degrees; legacy rotate tags use clockwise.
    angle = (frame.rotation or -float(stream.metadata.get('rotate', 0))) % 360
    if angle not in (0, 90, 180, 270):
        raise ValueError(f'不支持 {angle}° 的旋转信息，请先转正素材')
    w, h = frame.width * (stream.sample_aspect_ratio or 1), frame.height
    if angle in (90, 270):
        h, w = _fit(h, w)
    else:
        w, h = _fit(w, h)
    image = frame.to_image(width=w, height=h, interpolation='BICUBIC')
    if angle:
        image = image.transpose(Image.Transpose[f'ROTATE_{int(angle)}'])
    return _canvas(image)


def _video(path, offset, count, speed, required_end):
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
        step = 1000 * speed / FPS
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
                # Account for rounding in millisecond time bases (e.g. Matroska).
                boundary = end - min(0.5, tick / 2)
            else:
                span = getattr(current, 'duration', 0)
                end = (current.pts - origin + span) * tick if span else begin + previous_span
                boundary = end - 1e-6
            image = None
            while i < count and offset + i * step < boundary:
                if image is None:
                    image = _orient(current, stream)
                i += 1
                # Only repeated frames need protection against in-place overlays.
                yield image, i < count and offset + i * step < boundary
            if i == count and (required_end is None or required_end <= end + 1):
                return
            if following is None:
                needed = offset if required_end is None else required_end
                raise ValueError(f'视频仅到 {end:.1f} ms，需读到 {needed:.1f} ms，请提前入点或缩短镜头')
            current, begin = following, end


def _source(path, offset, count=1, speed=1, required_end=None):
    try:
        if path.suffix.lower() in STILLS:
            if offset:
                raise ValueError('照片的源入点应为 0 ms')
            with Image.open(path) as source:
                if getattr(source, 'is_animated', False):
                    raise ValueError('动图请放入 stickers，主画面请用照片或视频')
                ImageOps.exif_transpose(source, in_place=True)
                photo = source if source.mode == 'RGB' else source.convert('RGB')
                size = _fit(*photo.size)
                if size != photo.size:
                    photo = photo.resize(size, Image.Resampling.LANCZOS, reducing_gap=3)
                image = _canvas(photo)
            for i in range(count):
                yield image, i + 1 < count
        else:
            yield from _video(path, offset, count, speed, required_end)
    except (av.FFmpegError, OSError, Image.DecompressionBombError, ValueError) as exc:
        raise ValueError(f'读取画面失败（{path}）：{exc}') from exc


def sample(path, ms):
    """Return the same oriented RGB image used for rendering, without overlays."""
    if type(ms) is not int or ms < 0:
        raise ValueError('采样点须为非负整数毫秒')
    with closing(_source(path, ms)) as images:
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


def _text_layer(text, word, pos, count, title):
    # The script keeps its reading punctuation, but a screen break already marks a pause.
    display = '\n'.join(line.rstrip('，。；、,; ') for line in text.splitlines())
    patch = _caption(display if word in display else text, word, title)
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
            for a, b, other in occupied[pos]:
                if a < stop and first < b:
                    raise ValueError(f'{label} 与{other}同时占用{pos}区，请错开')
            occupied[pos].append((first, stop, label))
            try:
                layer = _text_layer(text, word, pos, stop - first, title)
            except ValueError as exc:
                raise ValueError(f'{label}：{exc}') from exc
            layers.append((first, stop, layer))
    return layers


def frames(plan, base):
    """Yield one 720x1280 yuv420p frame per rounded timeline tick."""
    cuts = shots(plan, base)
    converter = av.video.reformatter.VideoReformatter()
    with ExitStack() as stack:
        layers = _layers(plan, base, cuts[-1].end, stack)
        for n, cut in enumerate(cuts, 1):
            first, stop = _window(cut.start, cut.end, cuts[-1].end, f'镜头 {n}')
            required_end = cut.offset + (cut.end - cut.start) * cut.speed
            with closing(_source(cut.path, cut.offset, stop - first, cut.speed, required_end)) as images:
                for i, (canvas, shared) in enumerate(images, first):
                    for start, end, layer in layers:
                        if start <= i < end:
                            if shared:
                                canvas = canvas.copy()
                                shared = False
                            image, xy = layer(i - start)
                            canvas.paste(image, xy, image)
                    output = converter.reformat(av.VideoFrame.from_image(canvas), format='yuv420p')
                    output.pts = i
                    output.time_base = _TIME_BASE
                    yield output
