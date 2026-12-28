"""Move a working edit onto one measured, uninterrupted narration."""

from bisect import bisect_right
from math import ceil, nextafter
from operator import itemgetter
from pathlib import Path

from media import FPS, RATE, STILLS, resolve


_MS = RATE // 1000


def _frames(start, end, label):
    count = round(end * FPS / 1000) - round(start * FPS / 1000)
    if count < 1:
        raise ValueError(f'{label}：跟声后 {start}–{end} ms 不足一个输出帧，请重新安排切点')


def _position(ms, before, after, i):
    elapsed = ms - before[i]
    return after[i] + round(elapsed * (after[i + 1] - after[i]) / (before[i + 1] - before[i]))


def action_points(plan):
    """Map the first visible action, not the end of a gesture, after the voice edit."""
    points = plan.get('actions', [])
    if not isinstance(points, list):
        raise ValueError('actions 应为 [提示字幕号, 镜头号, 动作源毫秒] 的列表')
    cuts, cues = plan['shots'], plan['cues']
    for n, row in enumerate(points, 1):
        label = f'actions 第 {n} 项'
        if not isinstance(row, list) or len(row) != 3 or any(type(x) is not int for x in row):
            raise ValueError(f'{label}：需要三个整数 [提示字幕号, 镜头号, 动作源毫秒]')
        cue, shot, source = row
        if not 1 <= cue <= len(cues) or not 1 <= shot <= len(cuts):
            raise ValueError(f'{label}：字幕或镜头序号越界，从 1 开始')
        end, name, offset, _ = cuts[shot - 1]
        if name == '@bridge' or Path(name).suffix.lower() in STILLS:
            raise ValueError(f'{label}：动作要标在实拍视频上')
        start = cuts[shot - 2][0] if shot > 1 else 0
        speed = plan['speeds'][shot - 1] if 'speeds' in plan else 1
        elapsed = (source - offset) / speed
        # Invert the centre sampling in picture._video, including cut rounding.
        first, stop = round(start * FPS / 1000), round(end * FPS / 1000)
        frame = first + ceil(elapsed * (stop - first) / (end - start) - 0.5 - 1e-8)
        if source < offset or frame >= stop:
            raise ValueError(f'{label}：镜头 {shot} 没有播到所标的源时刻 {source} ms，请核对入点和动作')
        cue_end = cues[cue - 1][1]
        lead = start + elapsed - cue_end
        if lead < -1e-6 or frame < round(cue_end * FPS / 1000):
            raise ValueError(f'{label}：镜头 {shot} 动作在 {start + elapsed:.0f} ms，'
                             f'字幕 {cue}「{cues[cue - 1][3]}」到 {cue_end} ms 才说完。'
                             '把提示提前或多留起手，不能改标第二次动作')
        yield {'cue': cue, 'shot': shot, 'source_ms': source, 'cue_end_ms': cue_end,
               'at_ms': round(start + elapsed), 'lead_ms': round(lead), 'frame': frame}


def _action_start(source, start, end, speed):
    if 0 <= source < (end - start) * speed:
        # The last fraction of a millisecond still belongs to this shot.
        return min(start + round(source / speed), end - 1)


def sound_window(plan, base, item, n, *, path=None, remap=None):
    """Return the plan onset and, for a matched source cut, exact output sample bounds."""
    label = f'sounds 第 {n} 项'
    shots = plan['shots']
    total = shots[-1][0]
    if not isinstance(item, dict) or type(item.get('start_ms')) is not int or not 0 <= item['start_ms'] < total:
        raise ValueError(f'{label}：start_ms 须为片内整数毫秒')
    start = onset = item['start_ms']
    i = bisect_right(shots, start, key=itemgetter(0))
    if remap is not None:
        cuts, moved, speeds = remap
        onset = min(_position(start, cuts, moved, i), moved[i + 1] - 1)

    if 'duration_ms' not in item:
        return onset, None
    duration = item['duration_ms']
    if type(duration) is not int or duration <= 0:
        raise ValueError(f'{label}：duration_ms 须为正整数')

    end, name, offset, _ = shots[i]
    if 'in_ms' in item and name != '@bridge':
        if type(item['in_ms']) is not int or item['in_ms'] < 0:
            raise ValueError(f'{label}：in_ms 须为非负整数毫秒')
        source = item['in_ms'] - offset
        begin = shots[i - 1][0] if i else 0
        speed = plan['speeds'][i] if 'speeds' in plan else 1
        at = _action_start(source, begin, end, speed)
        matched = at == start
        if remap is not None:
            # Reproject the original source point, not its already rounded onset.
            begin, end, speed = moved[i], moved[i + 1], speeds[i]
            at = _action_start(source, begin, end, speed)
        if (matched or at == onset) and (name == item.get('path') or
                resolve(base, name).samefile(path or resolve(base, item.get('path')))):
            if source + duration > (end - begin) * speed + 1e-6:
                raise ValueError(f'{label}：同步现场声越过镜头 {i + 1} 的源出点，请缩短原片选段')
            left = begin * _MS + round(source * _MS / speed)
            right = begin * _MS + round((source + duration) * _MS / speed)
            if right <= left:
                raise ValueError(f'{label}：变速后不足一个音频采样，请延长原片选段')
            return at, (left, right)

    if start + duration > total or remap is not None and onset + duration > moved[-1]:
        raise ValueError(f'{label}：独立音效不得越过片尾')
    return onset, None


def follow_voice(plan: dict, original: list[tuple[int, int]], base) -> None:
    """Retain the intro and tail; only screen starts and the final voice end are anchors."""
    cues = plan['cues']
    before = [start for start, _ in original] + [original[-1][1]]
    after = [cue[0] for cue in cues] + [cues[-1][1]]
    cuts = [0] + [shot[0] for shot in plan['shots']]
    for n, (start, end, _, _) in enumerate(cues, 1):
        _frames(start, end, f'字幕 {n}')

    def move(ms):
        if ms <= before[0]:
            return ms
        if ms >= before[-1]:
            return after[-1] + (ms - before[-1])
        return _position(ms, before, after, bisect_right(before, ms) - 1)

    moved = [move(ms) for ms in cuts]
    speeds = []
    for n in range(1, len(moved)):
        start, end = moved[n - 1], moved[n]
        _frames(start, end, f'镜头 {n}')
        duration = end - start
        speed = plan['speeds'][n - 1] if 'speeds' in plan else 1
        previous = cuts[n] - cuts[n - 1]
        if previous != duration and plan['shots'][n - 1][1] != '@bridge':
            span = previous * speed
            speed = span / duration
            if duration * speed > span:
                speed = nextafter(speed, 0)
        speeds.append(speed)

    def window(start, end, label):
        if type(start) is not int or type(end) is not int or not 0 <= start < end <= cuts[-1]:
            raise ValueError(f'{label}：起止须是片长内递增的非负整数毫秒')
        start, end = move(start), move(end)
        _frames(start, end, label)
        return start, end

    titles = plan.get('titles', [])
    stickers = plan.get('stickers', [])
    sounds = plan.get('sounds', [])
    if not all(isinstance(items, list) for items in (titles, stickers, sounds)):
        raise ValueError('titles、stickers 和 sounds 必须是列表')
    title_times, sticker_times, sound_times = [], [], []
    for n, row in enumerate(titles, 1):
        if not isinstance(row, list) or len(row) != 5:
            raise ValueError(f'标题 {n}：需要 [开始毫秒, 结束毫秒, 位置, 文字, 提色词]')
        title_times.append(window(row[0], row[1], f'标题 {n}'))
    for n, item in enumerate(stickers, 1):
        if not isinstance(item, dict) or type(item.get('start_ms')) is not int or type(item.get('duration_ms')) is not int:
            raise ValueError(f'贴纸 {n}：开始时间和持续时间须为整数毫秒')
        start = item['start_ms']
        sticker_times.append(window(start, start + item['duration_ms'], f'贴纸 {n}'))
    for n, item in enumerate(sounds, 1):
        onset, _ = sound_window(plan, base, item, n, remap=(cuts, moved, speeds))
        sound_times.append(onset)

    # Commit only after every mapped window fits. Never edit the source plan on disk.
    for n, shot in enumerate(plan['shots'], 1):
        shot[0] = moved[n]
    if 'speeds' in plan or any(speed != 1 for speed in speeds):
        plan['speeds'] = speeds
    for row, times in zip(titles, title_times):
        row[:2] = times
    for item, (start, end) in zip(stickers, sticker_times):
        item.update(start_ms=start, duration_ms=end - start)
    for item, onset in zip(sounds, sound_times):
        item['start_ms'] = onset
