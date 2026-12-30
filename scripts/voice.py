"""One dry take per uninterrupted narration, independent of screen breaks."""

from contextlib import chdir
from dataclasses import dataclass
from fractions import Fraction
from hashlib import file_digest, sha256
from itertools import pairwise
from pathlib import Path
import re
from tempfile import NamedTemporaryFile

import av
import numpy as np

from alignment import boundaries, speech_tokens
from media import RATE, ROOT, resolve
from pauses import tighten
from sound import _balance


_MODEL = ROOT / 'voice'
_MS = RATE // 1000
_MAX_TEMPO = 1.12
_DEFAULT_ENGINE = 'mambo-pure'
_BATCH_NAMES = {'qwen3': '千问', 'mambo-pure': '纯曼波', 'mambo': '曼波'}
_MELO_SPEED = 0.94
_MELO_QUOTES = str.maketrans('', '', '“”‘’「」『』"')
# Conversational Mandarin, including normal pauses. Native cadence varies per text.
_CHARS_PER_SECOND = 4.75


@dataclass
class Take:
    last: int  # One-based, inclusive. The dictionary key is the first cue.
    samples: np.ndarray
    pauses: list[dict]
    tokens: list | None = None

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
            # Leave commas and line wraps inside the same spoken sentence.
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
    # Bring consonants forward on the bundled female voice, not on source recordings.
    return _filter(_mono((frame,)), 'equalizer', 'f=1700:t=q:w=0.72:g=3.6')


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


def _filter(samples, effect, options):
    graph = av.filter.Graph()
    graph.link_nodes(
        graph.add_abuffer(sample_rate=RATE, format='flt', layout='mono'),
        graph.add(effect, options), graph.add('abuffersink'),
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
    if not parts:
        raise ValueError(f'人声过短，无法完成声音处理：{effect}')
    return parts[0] if len(parts) == 1 else np.concatenate(parts)


def _tempo(samples, tempo):
    return samples if tempo == 1 else _filter(samples, 'atempo', str(tempo))


def _fit(samples, available):
    if len(samples) <= available or len(samples) > available * _MAX_TEMPO:
        return samples
    # atempo rounds to waveform boundaries. Leave a small margin; never cut the tail.
    target = available - min(24 * _MS, available // 30)
    fitted = _tempo(samples, min(_MAX_TEMPO, len(samples) / target))
    return fitted if len(fitted) <= available else samples


def _save(path, samples):
    with NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        temp = Path(tmp.name)
    try:
        with temp.open('wb') as out:
            np.save(out, samples, allow_pickle=False)
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def _runs(cues, files, readings):
    """Keep one spoken script per take, independent of the displayed wording."""
    first = 1
    while first <= len(cues):
        last = first
        if cues[first - 1][2] == '配音':
            if str(first) not in files:
                while last < len(cues) and cues[last][2] == '配音' and str(last + 1) not in files:
                    last += 1
            lines = [readings.get(str(i), cues[i - 1][3]) for i in range(first, last + 1)]
            yield first, last, lines
        first = last + 1


def _text(lines):
    # Only the writer's punctuation, not a line wrap or shot change, marks a pause.
    return ''.join(line.strip() for cue in lines for line in cue.splitlines())


def _cache_waves(entries, waves, keep):
    for prompt, wav in zip(entries, waves, strict=True):
        samples = _trim(_recording(wav))
        _save(entries[prompt], samples)
        if keep is not None:
            keep[prompt] = samples


def _batch_takes(runs, files, cache, backend, speaker, story):
    if backend == 'mambo-pure':
        import mambo_voice
        prompts = {i: _text(lines) for i, _, lines in runs if str(i) not in files}
        targets = {t: cache / f'mambo-pure-{RATE}-{mambo_voice.pure_cache_key(t, story)}.npy'
                   for t in dict.fromkeys(prompts.values())}
    else:
        import qwen_voice as qwen
        prompts = {i: qwen.Prompt(_text(lines), speaker or 'Vivian', story)
                   for i, _, lines in runs if str(i) not in files}
        # The Chinese guide is the same dry take an A/B run of Vivian would generate.
        guides = {p: cache / f'qwen3-{RATE}-{qwen.cache_key(p)}.npy'
                  for p in dict.fromkeys(prompts.values())}
        targets = guides
        if backend == 'mambo':
            import mambo_voice
            targets = {p: cache / f'mambo-{RATE}-{mambo_voice.cache_key(g.name)}.npy'
                       for p, g in guides.items()}

    takes = {}
    missing = {}
    for p, path in targets.items():
        if path.is_file():
            takes[p] = np.load(path, allow_pickle=False)
        else:
            missing[p] = path
    if missing and backend == 'mambo-pure':
        print(f'本地纯曼波直读，生成 {len(missing)} 段新旁白…', flush=True)
        _cache_waves(missing, mambo_voice.synthesize_pure(list(missing), story), takes)
    elif missing:
        fresh = missing
        if backend == 'mambo':
            mambo_voice.check(p.text for p in missing)
            fresh = {p: guides[p] for p in missing if not guides[p].is_file()}
        if fresh:
            print(f'本地千问 3 TTS · {speaker or "Vivian"}，生成 {len(fresh)} 段新旁白…', flush=True)
            _cache_waves(fresh, qwen.synthesize(list(fresh)), takes if backend == 'qwen3' else None)
        if backend == 'mambo':
            print(f'本地曼波中文，按整段中文引读生成 {len(missing)} 段旁白…', flush=True)
            inputs = [(p.text, str(guides[p].resolve())) for p in missing]
            _cache_waves(missing, mambo_voice.synthesize(inputs, RATE), takes)
    return {i: takes[p] for i, p in prompts.items()}


def _paced_take(last, samples, lines, speed, story, name):
    # Keep room to change speakers or respond to the owner's request. Never insert silence.
    samples, pauses = tighten(samples, synthetic_pause_ms=260 if story else 140)
    count = sum(ch.isalnum() for line in lines for ch in line)
    if not count:
        raise ValueError(f'{name}旁白需要可朗读的文本')
    # Measure the whole utterance so pauses and emphasis within it remain relative.
    tempo = len(samples) * _CHARS_PER_SECOND * speed / (count * RATE)
    tempo = max(0.8, min(1.25, tempo))
    audio = _tempo(samples, tempo)
    print(f'{name} {count} 字，收停顿后 {len(samples) / RATE:.2f} 秒，'
          f'保调 {tempo:.3f} 倍，实测 {count * RATE / len(audio):.2f} 字/秒')
    return Take(last, audio, pauses)


def _retime(cues, first, take, lines):
    # Move only screen boundaries. Never split, fade or rebalance at a subtitle.
    start = cues[first - 1][0]
    points = boundaries(take.samples, lines, tokens=take.tokens)
    points.append(take.duration_ms)
    for index, (left, right) in enumerate(pairwise(points), first - 1):
        cues[index][:2] = [start + left, start + right]


class _Melo:
    """Share the audition cache and the exact performance across timing and export."""

    def __init__(self, cache, speed):
        self.rules, self.stamp = _model_files()
        self.cache, self.speed = cache, speed
        self.engine = None

    def read(self, lines):
        # Quotation marks have no phones in Melo. Keep them on screen, but let
        # a final question mark before a closing quote mark a spoken boundary.
        text = _text(lines).translate(_MELO_QUOTES)
        key = sha256(repr(('melo-sentences-v3', self.stamp, float(self.speed), text)).encode()).hexdigest()
        entry = self.cache / f'voice-v1-{RATE}-{key}.npy'
        if entry.is_file():
            return np.load(entry, allow_pickle=False)
        if self.engine is None:
            self.engine = _engine(self.rules)
        # One long request can run a question straight into its answer. Keep
        # sentence ends, not screen breaks, and match levels before the mix.
        parts = []
        for sentence in re.split(r'(?<=[。！？!?])\s*(?=\w)', text):
            # Give Melo a silent lead-in rather than starting on the first consonant.
            samples = _trim(_synthesize(self.engine, '。' + sentence, self.speed))
            _balance(samples[None, :], '中文女声', 0.10, 0.90)
            parts.append(samples)
        samples = parts[0] if len(parts) == 1 else np.concatenate(parts)
        _save(entry, samples)
        return samples


def _settings(options, story):
    """Use the same voice and pacing for pre-edit timing and the finished film."""
    if not isinstance(options, dict) or options.keys() - {'engine', 'speaker', 'speed', 'readings', 'files', 'track'}:
        raise ValueError('narration 应为对象，只支持 engine、speaker、speed、readings、files 和 track')
    backend = options.get('engine', _DEFAULT_ENGINE)
    if backend not in ('qwen3', 'mambo-pure', 'mambo', 'melo'):
        raise ValueError('narration.engine 只支持 qwen3、mambo-pure、mambo 或 melo')
    speaker = options.get('speaker', 'Vivian' if backend == 'qwen3' else None)
    if 'speaker' in options and (backend != 'qwen3' or speaker not in ('Vivian', 'Ryan')):
        raise ValueError('narration.speaker 仅适用于 qwen3，须为 Vivian 或 Ryan')
    if backend == 'mambo-pure':
        default_speed = 1.08
    elif backend == 'melo':
        default_speed = _MELO_SPEED
    else:
        default_speed = 1.05 if story else 1.14
    speed = options.get('speed', default_speed)
    if type(speed) not in (int, float) or not 0.8 <= speed <= 1.25:
        raise ValueError('narration.speed 应为 0.8 至 1.25 的数字，只控制合成语速')
    return backend, speaker, speed


def time_script(path, speed, *, voice, story):
    """Measure an uninterrupted script before any footage or shot timings are chosen."""
    options = {'engine': 'qwen3', 'speaker': 'Ryan'} if voice == 'ryan' else {'engine': voice or _DEFAULT_ENGINE}
    if speed is not None:
        options['speed'] = speed
    backend, speaker, speed = _settings(options, story)
    options['speed'] = speed
    lines = [s.strip() for s in path.read_text(encoding='utf-8-sig').splitlines() if s.strip()]
    if not lines or not all(any(c.isalnum() for c in line) for line in lines):
        raise ValueError('口播文件须有可读文字，每行一屏，标点跟随前文')
    cache = path.parent / '.配音缓存'
    cache.mkdir(exist_ok=True)
    label = speaker or _BATCH_NAMES.get(backend, 'Melo')
    print(f'本条配音｜{label} · {"住户揭晓" if story else "实拍"} · 语速 {speed:g}', flush=True)
    if backend == 'melo':
        take = Take(len(lines), _Melo(cache, speed).read(lines), [])
    else:
        runs = [(1, len(lines), lines)]
        raw = _batch_takes(runs, {}, cache, backend, speaker, story)
        take = _paced_take(len(lines), raw[1], lines, speed, story, label)
    take.tokens = speech_tokens(take.samples)
    print('干声听写（同音字以实听为准）｜' + ''.join(token for _, token in take.tokens))
    cues = [[0, 0, '配音', line] for line in lines]
    _retime(cues, 1, take, lines)
    return {'narration': options, 'cues': cues}, take


def narrate(plan, base, cache: Path, *, measure=False) -> dict[int, Take]:
    """Resolve the working plan's captions and keep one waveform per take."""
    if 'mix' in plan:
        return {}
    cues = plan['cues']
    options = plan.get('narration', {})
    story = 'story' in plan
    backend, speaker, speed = _settings(options, story)
    batch_name = _BATCH_NAMES.get(backend)
    files = options.get('files', {})
    numbers = {str(i) for i, cue in enumerate(cues, 1) if cue[2] == '配音'}
    if not isinstance(files, dict) or files.keys() - numbers:
        raise ValueError('narration.files 应为对象，键为从 1 开始的「配音」字幕序号字符串')
    readings = options.get('readings', {})
    if not isinstance(readings, dict) or readings.keys() - numbers:
        raise ValueError('narration.readings 应为对象，键为从 1 开始的「配音」字幕序号字符串')
    for key, line in readings.items():
        if not isinstance(line, str) or not any(ch.isalnum() for ch in line):
            raise ValueError(f'narration.readings 第 {key} 条须填写整句非空、可朗读的文字')
    runs = list(_runs(cues, files, readings))
    if 'track' in options:
        if files or len(runs) != 1:
            raise ValueError('narration.track 需要一组连续的「配音」字幕，不能跨原声、仅字或与逐句录音混用')
        if not isinstance(options['track'], str) or not options['track'].strip():
            raise ValueError('narration.track 需要本地整段纯人声路径')
    if not runs:
        return {}

    cache.mkdir(parents=True, exist_ok=True)
    batch = {}
    if batch_name and 'track' not in options and len(files) < len(numbers):
        batch = _batch_takes(runs, files, cache, backend, speaker, story)
    follow = bool(batch) and not files and len(numbers) == len(cues)
    result = {}
    overflow = []
    melo = None
    for first, last, lines in runs:
        start = cues[first - 1][0]
        stop = cues[last][0] if last < len(cues) else plan['shots'][-1][0]
        slot = stop - start
        label = str(first) if first == last else f'{first}–{last}'
        recorded_line = str(first) in files
        try:
            if first in batch:
                take = _paced_take(last, batch[first], lines, speed, story, speaker or batch_name)
            else:
                if recorded_line or 'track' in options:
                    source = resolve(base, files[str(first)] if recorded_line else options['track'])
                    with source.open('rb') as stream:
                        key = file_digest(stream, 'sha256').hexdigest()
                    entry = cache / f'voice-v1-{RATE}-{key}.npy'
                    if entry.is_file():
                        samples = np.load(entry, allow_pickle=False)
                    else:
                        samples = _trim(_recording(source))
                        _save(entry, samples)
                else:
                    if melo is None:
                        melo = _Melo(cache, speed)
                    samples = melo.read(lines)

                if recorded_line:
                    take = Take(last, _fit(samples, slot * _MS), [])
                elif 'track' in options:
                    take = Take(last, *tighten(samples))
                else:
                    take = Take(last, samples, [])

            if measure:
                # Show what was heard before alignment, even if this take won't fit.
                take.tokens = speech_tokens(take.samples)
                heard = ''.join(token for _, token in take.tokens).strip()
                if not any(c.isalnum() for c in heard):
                    heard = '未识别到文字，请核对录音'
                print(f'字幕 {label} 干声听写｜{heard}')
            if follow:
                from retime import follow_voice
                original = [(cue[0], cue[1]) for cue in cues]
                _retime(cues, first, take, lines)
                follow_voice(plan, original, base)
                slot = plan['shots'][-1][0] - start
            elif not recorded_line and take.duration_ms <= slot:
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
