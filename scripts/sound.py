"""Decode local audio windows and assemble a stereo, planar float32 soundtrack."""

import math
from pathlib import Path

import av
import numpy as np

from media import RATE, resolve, shots
from voice import Take


_MS = RATE // 1000
# A video cut can straddle the last AAC packet or a rounded video frame.
_TAIL = 40 * _MS


def _frames(container, stream):
    # Duplicate mono when placing it; a mono-to-stereo rematrix can attenuate it.
    layout = 'mono' if stream.codec_context.channels == 1 else 'stereo'
    converter = av.AudioResampler(format='fltp', layout=layout, rate=RATE)
    for frame in container.decode(stream):
        yield from converter.resample(frame)
    yield from converter.resample(None)


def _decode(container, offset_ms, dest):
    if not container.streams.audio:
        raise ValueError('没有音轨，请换有声音的文件或改用配音')
    audio = container.streams.audio[0]
    video = next((v for v in container.streams.video
                  if not v.disposition & av.stream.Disposition.attached_pic), None)
    origin = video if video is not None else audio
    zero = (round(origin.start_time * origin.time_base * RATE) if origin.start_time is not None
            else round((container.start_time or 0) * RATE / av.time_base))
    first = round(audio.start_time * audio.time_base * RATE) if audio.start_time is not None else zero
    start = zero + offset_ms * _MS
    seek = start - first > RATE
    if seek:
        # Decode some pre-roll for compressed formats, then trim by presentation time.
        container.seek(int((start - RATE // 2) / (RATE * audio.time_base)), stream=audio)

    end = dest.shape[1]
    cursor = None
    written = 0
    for frame in _frames(container, audio):
        if frame.pts is None:
            if cursor is None and seek:
                raise ValueError('音轨缺少定位时间戳，请先转为 WAV 或重新封装视频')
            pos = cursor if cursor is not None else first - start
        else:
            pos = round(frame.pts * frame.time_base * RATE) - start
            # Millisecond container clocks round packet times. Keep contiguous PCM
            # contiguous but preserve real gaps and the A/V start offset.
            if cursor is not None and abs(pos - cursor) <= _MS:
                pos = cursor
        cursor = pos + frame.samples
        if pos >= end:
            break
        if cursor <= 0:
            continue
        left, right = max(0, pos), min(end, cursor)
        dest[:, left:right] = frame.to_ndarray()[:, left - pos:right - pos]
        written = max(written, right)
        if written == end:
            break
    return written


def _load(path, dest, offset_ms=0, *, required=True):
    """Fill a zeroed destination, returning the part covered by the file."""
    try:
        with av.open(str(path), options={'protocol_whitelist': 'file'}) as container:
            count = _decode(container, offset_ms, dest)
    except (av.FFmpegError, OSError, ValueError, OverflowError) as exc:
        raise ValueError(f'{path}：无法从 {offset_ms} 毫秒读取音频：{exc}') from exc
    if not count or (required and dest.shape[1] - count > _TAIL):
        raise ValueError(f'{path}：从 {offset_ms} 毫秒起音轨只有 {count // _MS} 毫秒，'
                         f'请检查入点或提供足够长的音频（需 {dest.shape[1] // _MS} 毫秒）')
    return dest[:, :count]


def _peak(data, label):
    peak = float(max(data.max(), -data.min()))
    if not math.isfinite(peak) or peak < 1e-6:
        raise ValueError(f'{label}：音频无效或整段静音，请检查音源、音轨和入点')
    return peak


def _balance(data, label, target, ceiling):
    peak = _peak(data, label)
    energy = np.einsum('ij,ij->', data, data, dtype=np.float64)
    rms = math.sqrt(energy / data.size)
    data *= min(target / rms, ceiling / peak, 12.0)


def _fade(data, attack_ms, release_ms):
    for edge, ms in ((data, attack_ms), (data[:, ::-1], release_ms)):
        size = min(data.shape[1] // 2, ms * _MS)
        edge[:, :size] *= np.linspace(0, 1, size, dtype=np.float32)


def _speech(plan, base, voices, track):
    cues = plan['cues']
    cuts = shots(plan, base) if any(c[2] == '原声' for c in cues) else []
    windows = []
    covered = 0
    for i, (start, end, kind, _) in enumerate(cues, 1):
        if i <= covered or kind == '仅字':
            continue
        label = f'第 {i} 条{kind}'
        left = start * _MS
        if kind == '配音':
            take = voices.get(i)
            if take is None or not take.samples.size:
                raise ValueError(f'{label}缺失，请先生成或指定录音')
            covered = take.last
            right = left + take.samples.size
            limit = cues[covered][0] * _MS if covered < len(cues) else track.shape[1]
            if right > limit:
                raise ValueError(f'{label}超出可用时长，请缩短文案或调整时间')
            part = track[:, left:right]
            part[:] = take.samples
            _fade(part, 3, 5)
        else:
            right = end * _MS
            for shot in cuts:
                a, b = max(start, shot.start), min(end, shot.end)
                if a >= b:
                    continue
                if shot.speed != 1:
                    raise ValueError(f'{label}跨入 {a} 毫秒处的变速镜头，请恢复原速或改用配音')
                piece = track[:, a * _MS:b * _MS]
                used = _load(shot.path, piece, shot.offset + a - shot.start)
                _fade(used, 3, 3)
        _balance(track[:, left:right], label, 0.13, 0.88)
        windows.append((left, right))
    return windows


def _music(path, bed, windows):
    source = _load(path, bed, required=False)
    _balance(source, path, 0.075, 0.45)
    length = source.shape[1]
    total = bed.shape[1]
    if total - length > _TAIL:
        if length < RATE:
            raise ValueError(f'{path}：背景音乐不足 1 秒，请换用较长的音乐或放入 sounds')
        # Blend the seam once; repeat the resulting period, not the dry intro.
        overlap = 200 * _MS
        blend = np.linspace(0, 1, overlap, dtype=np.float32)
        source[:, -overlap:] *= 1 - blend
        source[:, -overlap:] += source[:, :overlap] * blend
        period = length - overlap
        for pos in range(length, total, period):
            size = min(total - pos, period)
            bed[:, pos:pos + size] = source[:, overlap:overlap + size]
    if windows:
        # Take the minimum of nearby ramps so short speech gaps don't pump.
        gain = np.ones(total, dtype=np.float32)
        attack = np.linspace(1, 0.3, 120 * _MS, dtype=np.float32)
        release = np.linspace(0.3, 1, 320 * _MS, dtype=np.float32)
        for left, right in windows:
            before = gain[max(0, left - attack.size):left]
            after = gain[right:right + release.size]
            np.minimum(before, attack[attack.size - before.size:], out=before)
            gain[left:right] = 0.3
            np.minimum(after, release[:after.size], out=after)
        bed *= gain
    _fade(bed, 100, 500)


def _effects(items, base, track):
    total = track.shape[1] // _MS
    for i, item in enumerate(items, 1):
        label = f'sounds 第 {i} 项'
        if not isinstance(item, dict) or 'path' not in item:
            raise ValueError(f'{label}需要 path 和 start_ms')
        start = item.get('start_ms')
        offset = item.get('in_ms', 0)
        gain = item.get('gain_db', 0)
        if type(start) is not int or not 0 <= start < total or type(offset) is not int or offset < 0:
            raise ValueError(f'{label}的 start_ms 须在片内，in_ms 须为非负整数毫秒')
        duration = item.get('duration_ms', total - start)
        if type(duration) is not int or not 0 < duration <= total - start:
            raise ValueError(f'{label}的 duration_ms 须为正整数且不得越过片尾')
        if type(gain) not in (int, float) or not -60 <= gain <= 24:
            raise ValueError(f'{label}的 gain_db 须在 -60 到 24 之间')
        path = resolve(base, item['path'])
        layer = np.zeros((2, duration * _MS), dtype=np.float32)
        clip = _load(path, layer, offset, required='duration_ms' in item)
        _peak(clip, path)
        _fade(clip, 1, 15)
        if gain:
            clip *= 10 ** (gain / 20)
        left = start * _MS
        track[:, left:left + clip.shape[1]] += clip


def _limit(track):
    # Linked stereo gain with one block of lookahead. Both ends of each ramp
    # respect that block's peak; a loud effect needn't quiet the entire movie.
    if _peak(track, '成片') <= 0.89:
        return
    step = 10 * _MS
    starts = np.arange(0, track.shape[1], step)
    high = np.maximum.reduceat(track, starts, axis=1).max(axis=0)
    low = np.minimum.reduceat(track, starts, axis=1).min(axis=0)
    caps = 0.89 / np.maximum(np.maximum(high, -low), 0.89)
    ramp = np.arange(step, dtype=np.float32) / step
    current = caps[0]
    for i, start in enumerate(starts):
        target = min(current + 0.07, caps[i], caps[min(i + 1, len(caps) - 1)])
        if current < 1 or target < 1:
            block = track[:, start:start + step]
            block *= current + (target - current) * ramp[:block.shape[1]]
        current = target


def mixdown(plan: dict, base: Path, voices: dict[int, Take]) -> np.ndarray:
    """Each take has a single gain envelope across all of its screens."""
    items = plan.get('sounds', [])
    if not isinstance(items, list):
        raise ValueError('sounds 须为音效列表')
    track = np.zeros((2, plan['shots'][-1][0] * _MS), dtype=np.float32)
    if 'mix' in plan:
        if voices or items or 'music' in plan or 'narration' in plan:
            raise ValueError('mix 是完整总混，不能同时设置配音、music 或 sounds')
        path = resolve(base, plan['mix'])
        _load(path, track)
        _peak(track, path)
        return track

    windows = _speech(plan, base, voices, track)
    if 'music' in plan:
        bed = np.zeros_like(track)
        _music(resolve(base, plan['music']), bed, windows)
        track += bed
    _effects(items, base, track)
    _limit(track)
    return track
