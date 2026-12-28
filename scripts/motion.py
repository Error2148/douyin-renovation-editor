"""Picture-only continuity checks. No timestamps, audio or caption activity as proxies."""

from pathlib import Path
from zlib import crc32

import numpy as np
from PIL import Image

from media import FPS, STILLS


_SAME, _NEW, _PHOTO, _CARD = range(4)
_REVIEW = round(.2 * FPS)
_STOP = round(.6 * FPS)


def _spans(mask):
    # Half-open intervals, including a run that reaches the last frame.
    edges = np.flatnonzero(np.diff(mask, prepend=False, append=False)).tolist()
    return zip(edges[::2], edges[1::2])


def _when(first, stop):
    return f'{first / FPS:.2f}–{stop / FPS:.2f} 秒'


def _changed(grid, anchor):
    # One strong cell (e.g. a hand in a locked shot), a few moderate ones,
    # or a broad subtle change. Compare to the start of the hold, not a
    # sliding predecessor that could hide slow accumulated movement.
    delta = np.subtract(grid, anchor, dtype=np.int16)
    np.abs(delta, out=delta)
    peak = delta.max()
    return (peak >= 8 or (peak >= 4 and np.count_nonzero(delta >= 4) >= 3) or
            (peak >= 2 and np.count_nonzero(delta >= 2) * 100 >= delta.size))


class _Replay:
    """Look for the same sequence of distinct pictures, not cadence duplicates."""

    def __init__(self):
        self.recent = np.empty((6 * FPS, 16 * 9), dtype=np.int16)
        self.seen = {}
        self.pos = self.lag = 0
        self.longest = (0, 0)

    def reset(self):
        self.seen.clear()
        self.pos = self.lag = 0

    def update(self, image, grid, index):
        key = crc32(grid)
        pos = self.pos
        previous = self.seen.get(key)
        self.seen[key] = pos
        # Re-encoding can change the low bits. Also match recent, clearly
        # moving pictures if all 144 box averages recur within two levels.
        small = np.asarray(image.resize((9, 16), Image.Resampling.BOX)).ravel()
        size = len(self.recent)
        if previous is None and pos >= 2 and np.abs(self.recent[(pos - 1) % size] - small).max() >= 6:
            matches = np.flatnonzero(np.abs(self.recent[:pos] - small).max(axis=1) <= 2)
            if matches.size:
                previous = pos - 1 - int(((pos - 1 - matches) % size).min())
        self.recent[pos % size] = small
        self.pos += 1
        lag = pos - previous if previous is not None else 0
        if not lag or lag != self.lag:
            self.first, self.begin = index, pos
            self.lag = lag
        elif pos - self.begin >= 5 and index + 1 - self.first > self.longest[1] - self.longest[0]:
            self.longest = self.first, index + 1


class Motion:
    """Feed unpainted PIL RGB frames, or decoded studio-range Y images for QC."""

    def __init__(self, plan, *, decoded=False):
        self._shots = iter(plan['shots'])
        self._stop = 0
        self._events = bytearray()
        self._black = bytearray()
        self._decoded = decoded
        self._anchor = None
        self._replay = _Replay()
        self._reuse = {}

    def reuse(self, shot, index):
        """A second output tick from the same decoded frame, independent of pixel change."""
        if shot not in self._reuse:
            self._reuse[shot] = {'shot': shot, 'first_frame': index, 'extra_frames': 0}
        self._reuse[shot]['extra_frames'] += 1

    def push(self, canvas, index):
        if index >= self._stop:
            end, name, *_ = next(self._shots)
            self._stop = round(end * FPS / 1000)
            self._kind = _CARD if name == '@bridge' else _PHOTO if Path(name).suffix.lower() in STILLS else _NEW
            # No reset between video cuts, even when their filenames differ.
            if self._kind != _NEW:
                self._anchor = None
                self._replay.reset()
        if self._kind == _CARD or (self._kind == _PHOTO and not self._decoded):
            self._events.append(self._kind)
            self._black.append(0)
            return

        # 90 x 160 cells at delivery resolution. Average before converting to
        # luma; point sampling alone can miss the only moving patch entirely.
        factor = min(canvas.width // 90, canvas.height // 160)
        image = canvas.reduce(factor) if factor > 1 else canvas
        if image.mode != 'L':
            image = image.convert('L')
        grid = np.asarray(image)
        self._black.append(int(grid.max() < (24 if self._decoded else 1)))
        if self._kind == _PHOTO:
            self._events.append(_PHOTO)
        elif self._anchor is None or _changed(grid, self._anchor):
            self._events.append(_NEW)
            self._anchor = grid
            self._replay.update(image, grid, index)
        else:
            self._events.append(_SAME)

    def finish(self):
        events = np.frombuffer(self._events, dtype=np.uint8)
        black = np.frombuffer(self._black, dtype=np.bool_)
        checked = int(np.count_nonzero(events < _PHOTO))
        report = {'checked_frames': checked, 'photo_frames': self._events.count(_PHOTO),
                  'bridge_frames': self._events.count(_CARD), 'repeat_frames': self._events.count(_SAME),
                  'black_frames': int(black.sum()), 'max_hold_frames': int(checked > 0),
                  'min_updates_per_second': None, 'suspects': [], 'warnings': []}
        if not self._decoded:
            report['frame_reuse'] = list(self._reuse.values())

        def flag(reason, first, stop, hard):
            message = f'{_when(first, stop)}：{reason}'
            if hard:
                raise ValueError(f'{message}，请换实拍区间或检查剪辑单')
            report['warnings'].append(f'{message}，请逐帧回看')
            report['suspects'].append({'start_ms': round(first * 1000 / FPS),
                                       'end_ms': round(stop * 1000 / FPS), 'reason': reason})

        for first, stop in _spans(black):
            flag(f'意外黑帧 {stop - first} 帧', first, stop, stop - first >= 3 or stop - first == len(events))
        first, stop = self._replay.longest
        report['max_replay_frames'] = stop - first
        if stop - first >= _REVIEW:
            flag('连续画面重放', first, stop, stop - first >= _STOP)

        for start, end in _spans(events < _PHOTO):
            holds = []
            for a, b in _spans(events[start:end] == _SAME):
                first, stop = start + a - 1, start + b  # include the initial picture
                length = stop - first
                report['max_hold_frames'] = max(report['max_hold_frames'], length)
                if length >= _REVIEW:
                    flag(f'疑似停帧 {length} 帧', first, stop, length >= _STOP)
                    holds.append(first)
                    if len(holds) >= 3 and stop - holds[-3] <= 2 * FPS:
                        flag('两秒内反复停帧', holds[-3], stop, True)

            # Worst sliding second, even across several cuts. Count the first
            # picture once. A 25 fps source at 0.8x still has ~20 updates/s.
            if end - start >= FPS:
                sums = np.cumsum(events[start:end], dtype=np.int32)
                counts = 1 + sums[FPS - 1:] - sums[:1 - FPS]
                worst = int(counts.argmin())
                rate = int(counts[worst])
                previous = report['min_updates_per_second']
                if previous is None or rate < previous:
                    report['min_updates_per_second'] = rate
                if rate <= 15:
                    first = start + worst
                    flag(f'一秒仅 {rate} 幅有效画面', first, first + FPS, rate <= 12)
        return report
