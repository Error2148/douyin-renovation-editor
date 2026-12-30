"""Decode local audio windows and assemble a stereo, planar float32 soundtrack."""

import math
from pathlib import Path
from typing import TYPE_CHECKING

import av
import numpy as np

from media import RATE, resolve, shots
from retime import sound_window
from story import reveal_ms

if TYPE_CHECKING:
    from voice import Take


_MS = RATE // 1000
_SPEECH_LEVEL = 0.13
# A video cut can straddle the last AAC packet or a rounded video frame.
_TAIL = 40 * _MS


def _frames(container, stream):
    # Duplicate mono when placing it; a mono-to-stereo rematrix can attenuate it.
    layout = 'mono' if stream.codec_context.channels == 1 else 'stereo'
    converter = av.AudioResampler(format='fltp', layout=layout, rate=RATE)
    for frame in container.decode(stream):
        yield from converter.resample(frame)
    yield from converter.resample(None)


def _decode(container, offset_ms, dest, *, exact):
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
        if exact and left > written:
            raise ValueError(f'音轨在 {offset_ms + written // _MS} 毫秒处有缺口，请换用连续的音源')
        dest[:, left:right] = frame.to_ndarray()[:, left - pos:right - pos]
        written = max(written, right)
        if written == end:
            break
    return written


def _load(path, dest, offset_ms=0, *, required=True, exact=False):
    """Exact cuts need contiguous samples; other sources use a zeroed buffer."""
    try:
        with av.open(str(path), options={'protocol_whitelist': 'file'}) as container:
            count = _decode(container, offset_ms, dest, exact=exact)
    except (av.FFmpegError, OSError, ValueError, OverflowError) as exc:
        raise ValueError(f'{path}：无法从 {offset_ms} 毫秒读取音频：{exc}') from exc
    missing = dest.shape[1] - count
    if not count or (missing if exact else required and missing > _TAIL):
        raise ValueError(f'{path}：从 {offset_ms} 毫秒起音轨只有 {count // _MS} 毫秒，'
                         f'请检查入点或提供足够长的音频（需 {dest.shape[1] // _MS} 毫秒）')
    return dest[:, :count]


def _peak(data, label):
    peak = float(max(data.max(), -data.min()))
    if not math.isfinite(peak) or peak < 1e-6:
        raise ValueError(f'{label}：音频无效或整段静音，请检查音源、音轨和入点')
    return peak


def _rms(data):
    energy = np.einsum('ij,ij->', data, data, dtype=np.float64)
    return math.sqrt(energy / data.size)


def _balance(data, label, target, ceiling):
    peak = _peak(data, label)
    rms = _rms(data)
    gain = min(target / rms, ceiling / peak, 12.0)
    data *= gain
    return rms * gain


def _fade(data, attack_ms, release_ms):
    for edge, ms in ((data, attack_ms), (data[:, ::-1], release_ms)):
        size = min(data.shape[1] // 2, ms * _MS)
        edge[:, :size] *= np.linspace(0, 1, size, dtype=np.float32)


def _speech(plan, base, voices, track, cut_ms):
    cues = plan['cues']
    cuts = shots(plan, base) if any(c[2] == '原声' for c in cues) else []
    windows = []
    covered = 0
    for i, (start, end, kind, _) in enumerate(cues, 1):
        if i <= covered or kind == '仅字':
            continue
        label = f'第 {i} 条{kind}'
        left = start * _MS
        take = voices.get(i) if kind == '配音' else None
        if kind == '配音' and (take is None or not take.samples.size):
            raise ValueError(f'{label}缺失，请先生成或指定录音')
        right = left + take.samples.size if take is not None else end * _MS
        if cut_ms is not None and right > cut_ms * _MS:
            raise ValueError(f'{label}实际结束于 {(right + _MS - 1) // _MS} 毫秒，越过 {cut_ms} 毫秒的'
                             '揭晓切点；请缩短讲述或后移揭晓，不能截尾或压住亮相音乐')
        if take is not None:
            covered = take.last
            limit = cues[covered][0] * _MS if covered < len(cues) else track.shape[1]
            if right > limit:
                raise ValueError(f'{label}超出可用时长，请缩短文案或调整时间')
            part = track[:, left:right]
            part[:] = take.samples
            _fade(part, 3, 5)
        else:
            for shot in cuts:
                a, b = max(start, shot.start), min(end, shot.end)
                if a >= b:
                    continue
                if shot.path is None:
                    raise ValueError(f'{label}跨入 {a} 毫秒处的 @bridge 黑场字卡，字卡没有原声，请改用配音或仅字')
                if shot.speed != 1:
                    raise ValueError(f'{label}跨入 {a} 毫秒处的变速镜头，请恢复原速或改用配音')
                piece = track[:, a * _MS:b * _MS]
                used = _load(shot.path, piece, shot.offset + a - shot.start)
                _fade(used, 3, 3)
        # One plosive must not turn down a whole take and its musical bed.
        # The linked lookahead limiter handles short peaks after mixing.
        level = _balance(track[:, left:right], label, _SPEECH_LEVEL, math.inf if take is not None else 0.88)
        windows.append((left, right, level))
    return windows


def _duck(bed, windows, level, speech):
    if not windows:
        return
    gain = np.ones(bed.shape[1], dtype=np.float32)

    def dip(left, right, target):
        body = gain[left:right]
        np.minimum(body, target, out=body)
        for edge, ms in ((gain[:left][::-1], 120), (gain[right:], 320)):
            if edge.size:
                ramp = np.linspace(target, 1, ms * _MS, dtype=np.float32)
                part = edge[:ramp.size]
                np.minimum(part, ramp[:part.size], out=part)

    # Leave the take at one gain. A strong beat under a weak syllable can
    # still mask it even when the average separation is the intended 9 dB.
    step = 240 * _MS
    for left, right, rms in windows:
        floor = min(1.0, rms * 10 ** (-9 / 20) / level)
        dip(left, right, floor)
        for a in range(left, right, step):
            b = min(a + step, right)
            level_here = _rms(bed[:, a:b])
            if level_here:
                limit = _rms(speech[:, a:b]) * 0.5 / level_here
                if limit < floor:
                    # Do not mute the music on breaths or stack attenuation.
                    dip(a, b, max(floor * 0.5, limit))
    bed *= gain


def story_tracks(music, base, cut_ms, total_ms):
    if (not isinstance(music, dict) or not {'bed', 'reveal'} <= music.keys()
            or music.keys() - {'bed', 'reveal', 'bed_in_ms', 'reveal_in_ms'}):
        raise ValueError('story 的 music 需要 bed 和 reveal 两段配乐，可另填 bed_in_ms 和 reveal_in_ms')
    bed_in = music.get('bed_in_ms', 0)
    reveal_in = music.get('reveal_in_ms', 0)
    if any(type(ms) is not int or ms < 0 for ms in (bed_in, reveal_in)):
        raise ValueError('music 的 bed_in_ms 和 reveal_in_ms 须为非负整数毫秒')
    bed = resolve(base, music['bed'])
    reveal = resolve(base, music['reveal'])
    if bed.samefile(reveal) and bed_in < reveal_in + total_ms - cut_ms and reveal_in < bed_in + cut_ms:
        raise ValueError('music 的 bed 和 reveal 取自同一文件且区间重叠，请换曲或指定互不重叠的入点')
    return bed, bed_in, reveal, reveal_in


def _music(music, base, track, windows, cut_ms):
    total = track.shape[1]
    if cut_ms is None:
        if isinstance(music, dict):
            raise ValueError('分段 music 需要 story 的揭晓切点；其他片型请用单条音乐路径')
        path = resolve(base, music)
        bed = np.zeros_like(track)
        source = _load(path, bed, required=False)
    else:
        path, offset, song, song_in = story_tracks(music, base, cut_ms, total // _MS)
        total = cut_ms * _MS
        bed = np.empty_like(track[:, :total])
        source = _load(path, bed, offset, exact=True)
        # Speech ends before this slice. Decode straight into it so neither
        # the previous song nor a ducking release can bleed across the cut.
        reveal = track[:, total:]
        _load(song, reveal, song_in, exact=True)
        # Once speech stops the song is the foreground, not another ducked bed.
        # Measure the played phrase including its fade, especially on short walks.
        _fade(reveal, 2, 500)
        target = _SPEECH_LEVEL * 10 ** (1.5 / 20) if windows else 0.11
        _balance(reveal, f'music.reveal {song} @ {song_in} ms', target, 0.78)
        if _rms(reveal[:, :120 * _MS]) < 0.02:
            raise ValueError(f'music.reveal 从 {song_in} 毫秒起的首拍过轻或无声，请把入点对准亮相重拍')

    level = _balance(source, path, 0.075, 0.55)
    if level < 0.01:
        raise ValueError(f'{path}：底乐近乎无声，请检查音乐和入点')
    length = source.shape[1]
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
    _duck(bed, windows, level, track)
    _fade(bed, 3, 140 if cut_ms is not None else 500)
    track[:, :total] += bed


def _mix_at_speed(target, clip, label):
    # Use the exact sample-count ratio as rates, not a rounded multiple of RATE.
    # libswresample filters before decimation; shorten the filter for tiny cuts.
    count = target.shape[1]
    frame = av.AudioFrame.from_ndarray(clip, format='fltp', layout='stereo')
    frame.sample_rate = clip.shape[1]
    converter = av.AudioResampler(format='fltp', layout='stereo', rate=count, threads=1,
                                  options={'filter_size': str(min(32, max(1, count - 2)))})
    blocks = converter.resample(frame)
    blocks.extend(converter.resample(None))
    if sum(block.samples for block in blocks) != count:
        raise ValueError(f'{label}：重采样未覆盖完整选段，请调整现场声选段或镜头速度')
    pos = 0
    for block in blocks:
        for channel, plane in zip(target, block.planes):
            channel[pos:pos + block.samples] += np.frombuffer(plane, np.float32, count=block.samples)
        pos += block.samples


def _effects(plan, base, track):
    total = track.shape[1] // _MS
    for i, item in enumerate(plan.get('sounds', []), 1):
        label = f'sounds 第 {i} 项'
        if not isinstance(item, dict) or 'path' not in item:
            raise ValueError(f'{label}需要 path 和 start_ms')
        offset = item.get('in_ms', 0)
        gain = item.get('gain_db', 0)
        if type(offset) is not int or offset < 0:
            raise ValueError(f'{label}的 in_ms 须为非负整数毫秒')
        if type(gain) not in (int, float) or not -60 <= gain <= 24:
            raise ValueError(f'{label}的 gain_db 须在 -60 到 24 之间')
        path = resolve(base, item['path'])
        start, window = sound_window(plan, base, item, i, path=path)
        duration = item.get('duration_ms', total - start)
        alloc = np.empty if window is not None else np.zeros
        layer = alloc((2, duration * _MS), dtype=np.float32)
        clip = _load(path, layer, offset, required='duration_ms' in item, exact=window is not None)
        _peak(clip, path)
        _fade(clip, 1, 15)
        if gain:
            clip *= 10 ** (gain / 20)
        if window is not None:
            left, right = window
            if right - left != clip.shape[1]:
                _mix_at_speed(track[:, left:right], clip, label)
                continue
        else:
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


def mixdown(plan: dict, base: Path, voices: dict[int, 'Take']) -> np.ndarray:
    """Each take has a single gain envelope across all of its screens."""
    items = plan.get('sounds', [])
    if not isinstance(items, list):
        raise ValueError('sounds 须为音效列表')
    cut_ms = reveal_ms(plan)
    track = np.zeros((2, plan['shots'][-1][0] * _MS), dtype=np.float32)
    if 'mix' in plan:
        if voices or items or 'music' in plan or 'narration' in plan or cut_ms is not None:
            raise ValueError('mix 是完整总混，不能同时设置配音、music、sounds 或 story')
        path = resolve(base, plan['mix'])
        _load(path, track)
        _peak(track, path)
        return track

    windows = _speech(plan, base, voices, track, cut_ms)
    if 'music' in plan or cut_ms is not None:
        _music(plan.get('music'), base, track, windows, cut_ms)
    _effects(plan, base, track)
    _limit(track)
    if cut_ms is not None:
        cut = cut_ms * _MS
        before, after = _rms(track[:, :cut]), _rms(track[:, cut:])
        if before and after:
            gap = f'最后一段声音结束至亮相 {(cut - windows[-1][1]) / _MS:.0f} ms；' if windows else ''
            print(f'亮相对照｜{gap}成品段相对前段总混 {20 * math.log10(after / before):+.2f} dB。'
                  '连看尾句、第一拍和走拍，确认音乐接过前景，不能只看响度。')
    return track
