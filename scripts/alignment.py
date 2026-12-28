"""Locate subtitle changes in a single uninterrupted, dry voice track."""

import re
from unicodedata import normalize

import av
import numpy as np

from listen import Transcriber
from media import RATE

_MS = RATE // 1000
_DIGITS = str.maketrans('零〇一二两三四五六七八九', '001223456789')
_WORD = re.compile(r'(百分之)?([0-9十百千万亿]+)(?:[点.]([0-9]+))?(%)?|[^\W_]')
_MISMATCH = '这段人声与字幕不符或漏读过多，请核对录音和字幕顺序'


def _integer(text):
    for unit, value in (('亿', 10**8), ('万', 10000), ('千', 1000), ('百', 100), ('十', 10)):
        if unit in text:
            left, right = text.split(unit, 1)
            return _integer(left or '1') * value + _integer(right or '0')
    return int(text)


def _words(tokens):
    # A number can span several ASR tokens. Keep its first real timestamp.
    parts, times = [], []
    for ms, token in tokens:
        part = normalize('NFKC', token).casefold().translate(_DIGITS)
        parts.append(part)
        times.extend([ms] * len(part))
    words, stamps = [], []
    for match in _WORD.finditer(''.join(parts)):
        word = match[0]
        if match[2]:
            word = str(_integer(match[2]))
            if match[3]:
                word += '.' + match[3]
            if match[1] or match[4]:
                word += '%'
        words.append(word)
        stamps.append(times[match.start()])
    return words, stamps


def _align(script, heard):
    # Global edit distance keeps repeated phrases in order. A substitution
    # (often a homophone) keeps its timestamp but isn't evidence of a match.
    n, m = len(script), len(heard)
    allowance = (min(n, m) + 1) // 2
    if abs(n - m) > allowance:
        raise ValueError(_MISMATCH)
    cost = [list(range(m + 1))]
    for i, word in enumerate(script, 1):
        prev, row = cost[-1], [i]
        for j, token in enumerate(heard, 1):
            row.append(min(prev[j - 1] + (word != token), prev[j] + 1, row[-1] + 1))
        cost.append(row)
    if cost[n][m] > allowance:
        raise ValueError(_MISMATCH)

    links = [None] * n
    i, j = n, m
    while i and j:
        if cost[i][j] == cost[i - 1][j - 1] + (script[i - 1] != heard[j - 1]):
            links[i - 1] = j - 1
            i -= 1
            j -= 1
        elif cost[i][j] == cost[i - 1][j] + 1:
            i -= 1
        else:
            j -= 1
    return links


def _onset(power, before, token, following):
    # Token times are quantized to 60 ms and sometimes fall inside the gap.
    # Look either side, without crossing into the next syllable.
    # With no silence (two syllables run together), lead by one ASR frame
    # at most, never into the first half of the preceding syllable.
    guess = max(token - 60, (before + token) // 2)
    lo = max(4, (max(before + 40, token - 180) + 9) // 10)
    hi = min(len(power), min(token + 120, (token + following) // 2) // 10 + 1)
    if lo < hi:
        quiet = power[lo - 4:hi + 10].max() * 0.0025
        edges = [10 * i for i in range(lo, hi)
                 if power[i] > quiet >= power[i - 4:i].max() and power[i:i + 8].max() > 4 * quiet]
        if edges:
            return min(edges, key=lambda t: abs(t - guess)) - 25
    return guess


def speech_tokens(samples: np.ndarray) -> list:
    """Recognized syllables relative to the final dry take, before subtitle normalization."""
    listener = Transcriber()
    frame = av.AudioFrame.from_ndarray(samples[None, :], format='flt', layout='mono')
    frame.sample_rate = RATE
    listener.push(frame)
    return listener.finish()['tokens']


def boundaries(samples: np.ndarray, lines: list[str], *, tokens=None) -> list[int]:
    """Return screen starts in milliseconds relative to this take, not the video."""
    if not lines:
        return []
    if not samples.size:
        raise ValueError('没有可供字幕对齐的人声')
    if len(lines) == 1:
        return [0]
    screens = [_words([(0, line)])[0] for line in lines]
    if not all(screens):
        raise ValueError('连续旁白的每屏字幕都要有可朗读的文字')
    heard, times = _words(speech_tokens(samples) if tokens is None else tokens)
    script = [word for screen in screens for word in screen]
    links = _align(script, heard)

    size = 10 * _MS
    blocks = samples[:samples.size // size * size].reshape(-1, size)
    power = np.einsum('ij,ij->i', blocks, blocks)
    starts = [0]
    offset = 0
    for number, screen in enumerate(screens, 1):
        end = offset + len(screen)
        pairs = [(i, links[i]) for i in range(offset, end) if links[i] is not None]
        hits = sum(script[i] == heard[j] for i, j in pairs)
        missing = len(screen) - len(pairs)
        error = f'段内第 {number} 屏字幕无法与人声可靠对齐，请核对这句及前后文'
        if hits - missing < len(screen) // 3 or pairs[0][0] - offset > 2:
            raise ValueError(error)
        if offset:
            # Interpolate only missing initial syllables between actual neighbors.
            right, j = pairs[0]
            before, after = times[previous], times[j]
            token = before + (after - before) * (offset - left) // (right - left)
            following = times[j + 1] if j + 1 < len(times) else samples.size // _MS
            limit = after if right > offset else following
            start = _onset(power, before, token, limit)
            if after <= before or not starts[-1] < start < limit or start * _MS >= samples.size:
                raise ValueError(error)
            starts.append(start)
        left, previous = pairs[-1]
        offset = end
    return starts
