"""One dry take per uninterrupted narration, independent of screen breaks."""

from contextlib import chdir
from dataclasses import dataclass
from fractions import Fraction
from hashlib import file_digest, sha256
from itertools import pairwise
from pathlib import Path
from tempfile import NamedTemporaryFile

import av
import numpy as np

from alignment import boundaries
from media import RATE, ROOT, resolve
from pauses import tighten


_MODEL = ROOT / 'voice'
_MS = RATE // 1000
_MAX_TEMPO = 1.12


@dataclass
class Take:
    last: int  # One-based, inclusive. The dictionary key is the first cue.
    samples: np.ndarray
    pauses: list[dict]

    @property
    def duration_ms(self):
        return (self.samples.size + _MS - 1) // _MS


def _model_files():
    required = ('model.onnx', 'lexicon.txt', 'tokens.txt')
    rules = [name for name in ('date.fst', 'number.fst') if (_MODEL / name).is_file()]
    stamp = []
    for name in (*required, *rules):
        path = _MODEL / name
        if not path.is_file() or not path.stat().st_size:
            raise ValueError(f'缺少 voice/{name}，请重新解压完整技能包，或提供整段或逐句录音')
        # Re-extraction can change every mtime. Identical models must reuse
        # the auditioned performance, not draw a new rhythm for the edit.
        with path.open('rb') as stream:
            stamp.append((name, file_digest(stream, 'sha256').hexdigest()))
    return rules, stamp


def _engine(rules):
    try:
        import sherpa_onnx as sherpa
    except (ImportError, OSError) as exc:
        raise ValueError('无法加载本地配音引擎或 DLL，请使用完整技能包内的 Windows x64 运行环境') from exc

    # The native loader expects comma-separated FST names. Keep non-ASCII and
    # commas in the installation path out of all names during initialization.
    with chdir(_MODEL):
        vits = sherpa.OfflineTtsVitsModelConfig(
            model='model.onnx', lexicon='lexicon.txt', tokens='tokens.txt',
        )
        config = sherpa.OfflineTtsConfig(
            model=sherpa.OfflineTtsModelConfig(vits=vits, provider='cpu', num_threads=2),
            # Melo marks even commas as sentence breaks. Run a short promo in
            # one pass and leave silence untouched until we can measure it.
            rule_fsts=','.join(rules), max_num_sentences=-1, silence_scale=1.0,
        )
        if not config.validate():
            raise ValueError('本地配音模型配置无效，请恢复技能包原有的 voice 目录')
        return sherpa.OfflineTts(config)


def _mono(frames):
    converter = av.AudioResampler(format='flt', layout='mono', rate=RATE)
    parts = []
    for frame in frames:
        parts.extend(out.to_ndarray()[0] for out in converter.resample(frame))
    parts.extend(out.to_ndarray()[0] for out in converter.resample(None))
    if not parts:
        raise ValueError('未解码出音频，请检查录音或改用可朗读的文字')
    return parts[0] if len(parts) == 1 else np.concatenate(parts)


def _recording(path):
    with av.open(str(path), options={'protocol_whitelist': 'file'}) as source:
        if not source.streams.audio:
            raise ValueError('录音文件没有音轨，请提供含旁白的文件')
        return _mono(source.decode(audio=0))


def _synthesize(engine, text, speed):
    if not any(c.isalnum() for c in text):
        raise ValueError('没有可朗读的文字，纯符号请改为「仅字」')
    audio = engine.generate(text, sid=0, speed=speed)
    samples = np.asarray(audio.samples, dtype=np.float32)
    if not samples.size:
        raise ValueError('本句未合成出声音，请把生僻词或单位改写为汉字读法，或提供录音')
    frame = av.AudioFrame.from_ndarray(samples[None, :], format='flt', layout='mono')
    frame.sample_rate = audio.sample_rate
    return _mono((frame,))


def _trim(samples):
    # Trim only the outer edges. Keep the unedited take in the cache.
    levels = np.abs(samples)
    peak = levels.max()
    if not np.isfinite(peak) or peak < 1e-5:
        raise ValueError('配音为空白或含无效采样，请检查录音或改写本句')
    voiced = levels > peak * 0.005
    left = max(0, int(voiced.argmax()) - 30 * _MS)
    right = len(samples) - max(0, int(voiced[::-1].argmax()) - 60 * _MS)
    samples = samples[left:right]
    fade = min(4 * _MS, len(samples) // 2)
    if fade:
        ramp = np.linspace(0, 1, fade, dtype=np.float32)
        samples[:fade] *= ramp
        samples[-fade:] *= ramp[::-1]
    return samples


def _fit(samples, available):
    if len(samples) <= available or len(samples) > available * _MAX_TEMPO:
        return samples
    # atempo preserves pitch but rounds to waveform boundaries. Leave a small
    # margin and measure its actual output rather than slicing off the tail.
    target = available - min(24 * _MS, available // 30)
    tempo = min(_MAX_TEMPO, len(samples) / target)
    graph = av.filter.Graph()
    graph.link_nodes(
        graph.add_abuffer(sample_rate=RATE, format='flt', layout='mono'),
        graph.add('atempo', str(tempo)), graph.add('abuffersink'),
    ).configure()
    frame = av.AudioFrame.from_ndarray(samples[None, :], format='flt', layout='mono')
    frame.sample_rate = RATE
    frame.time_base = Fraction(1, RATE)
    frame.pts = 0
    graph.push(frame)
    graph.push(None)
    parts = []
    while True:
        try:
            parts.append(graph.pull().to_ndarray()[0])
        except av.error.EOFError:
            break
    if not parts or sum(map(len, parts)) > available:
        return samples
    return parts[0] if len(parts) == 1 else np.concatenate(parts)


def _save(path, samples):
    with NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        temp = Path(tmp.name)
    try:
        with temp.open('wb') as out:
            np.save(out, samples, allow_pickle=False)
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def _runs(cues, files):
    """Recorded lines and non-narrated screens are fixed timeline anchors."""
    first = 1
    while first <= len(cues):
        last = first
        if cues[first - 1][2] == '配音':
            if str(first) not in files:
                while last < len(cues) and cues[last][2] == '配音' and str(last + 1) not in files:
                    last += 1
            yield first, last
        first = last + 1


def _retime(cues, first, take, lines):
    # Move only screen boundaries. Never split, fade or rebalance at a subtitle.
    start = cues[first - 1][0]
    points = boundaries(take.samples, lines)
    points.append(take.duration_ms)
    for index, (left, right) in enumerate(pairwise(points), first - 1):
        cues[index][:2] = [start + left, start + right]


def narrate(plan, base, cache: Path, *, measure=False) -> dict[int, Take]:
    """Resolve the working plan's captions and keep one waveform per take."""
    if 'mix' in plan:
        return {}
    cues = plan['cues']
    options = plan.get('narration', {})
    if not isinstance(options, dict) or options.keys() - {'speed', 'files', 'track'}:
        raise ValueError('narration 应为对象，只支持 speed、files 和 track')
    speed = options.get('speed', 1.05)
    if type(speed) not in (int, float) or not 0.8 <= speed <= 1.25:
        raise ValueError('narration.speed 应为 0.8 至 1.25 的数字，只控制合成语速')
    files = options.get('files', {})
    numbers = {str(i) for i, cue in enumerate(cues, 1) if cue[2] == '配音'}
    if not isinstance(files, dict) or files.keys() - numbers:
        raise ValueError('narration.files 应为对象，键为从 1 开始的「配音」字幕序号字符串')
    runs = list(_runs(cues, files))
    if 'track' in options:
        if files or len(runs) != 1:
            raise ValueError('narration.track 需要一组连续的「配音」字幕，不能跨原声、仅字或与逐句录音混用')
        if not isinstance(options['track'], str) or not options['track'].strip():
            raise ValueError('narration.track 需要本地整段纯人声路径')
    if not runs:
        return {}

    cache.mkdir(parents=True, exist_ok=True)
    result = {}
    overflow = []
    engine = stamp = None
    for first, last in runs:
        start = cues[first - 1][0]
        stop = cues[last][0] if last < len(cues) else plan['shots'][-1][0]
        slot = stop - start
        label = str(first) if first == last else f'{first}–{last}'
        lines = [cue[3] for cue in cues[first - 1:last]]
        recorded_line = str(first) in files
        try:
            if recorded_line or 'track' in options:
                source = resolve(base, files[str(first)] if recorded_line else options['track'])
                with source.open('rb') as stream:
                    key = file_digest(stream, 'sha256').hexdigest()
            else:
                source = None
                if stamp is None:
                    rules, stamp = _model_files()
                # Only the writer's punctuation, not a line wrap or shot change, marks a pause.
                text = ''.join(line.strip() for cue in lines for line in cue.splitlines())
                key = sha256(repr(('continuous', stamp, float(speed), text)).encode()).hexdigest()

            entry = cache / f'voice-v1-{RATE}-{key}.npy'
            if entry.is_file():
                samples = np.load(entry, allow_pickle=False)
            else:
                if source is not None:
                    samples = _recording(source)
                else:
                    if engine is None:
                        engine = _engine(rules)
                    samples = _synthesize(engine, text, speed)
                samples = _trim(samples)
                _save(entry, samples)

            if recorded_line:
                take = Take(last, _fit(samples, slot * _MS), [])
            else:
                take = Take(last, *tighten(samples))
                if take.duration_ms <= slot:
                    _retime(cues, first, take, lines)
            result[first] = take
        except (OSError, ValueError, RuntimeError, av.error.FFmpegError) as exc:
            raise ValueError(f'第 {label} 条字幕配音失败：{exc}') from exc

        if take.duration_ms > slot and not measure:
            limit = '下一段' if last < len(cues) else '片尾'
            overflow.append(f'第 {label} 条实测 {take.duration_ms} ms，可用 {slot} ms；缩稿，'
                            f'或将{limit}移至 {start + take.duration_ms} ms 或更晚')
    if overflow:
        raise ValueError('配音超时，已缓存完整录音，未截断尾字：\n' + '\n'.join(overflow))
    return result
