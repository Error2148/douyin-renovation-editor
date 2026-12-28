"""Shorten only the quiet centres of internal narration pauses."""

import numpy as np

from media import RATE


_STEP = 5  # milliseconds
_FRAME = RATE * _STEP // 1000
_QUIET = 0.004  # -24 dB in mean-square power


def _quiet_centres(power, left, right, limit, split):
    # The crossfade needs two quiet frames (10 ms) on either side.
    guard = 2
    window = power[left - guard:right + guard + 1]
    if window.max() <= limit:
        yield left, right
    elif split:
        # A soft tail or breath may interrupt a much longer pause. Keep the
        # breath and its margins, only joining across continuous silence.
        edges = np.flatnonzero(np.diff(window <= limit, prepend=False, append=False))
        for start, stop in zip(edges[::2], edges[1::2]):
            if (stop - start) * _STEP >= 140:
                yield left + int(start), left + int(stop) - 2 * guard - 1


def tighten(samples: np.ndarray, *, synthetic_pause_ms=None) -> tuple[np.ndarray, list[dict]]:
    """Only on synthesized takes, shorten long quiet intervals around a breath."""
    count = len(samples) // _FRAME
    if count * _STEP < 140:
        return samples, []

    frames = samples[:count * _FRAME].reshape(count, _FRAME)
    power = np.einsum('ij,ij->i', frames, frames) / _FRAME
    peak = power.max()
    if not peak:
        return samples, []

    # Exclude deep silence from the speech reference even in long recordings.
    threshold = np.percentile(power[power > peak * 1e-4], 90) * _QUIET
    quiet = power < threshold
    edges = np.flatnonzero(np.diff(quiet)) + 1
    if quiet[0]:
        edges = edges[1:]  # Ignore leading silence; zip drops an open trailing gap.

    max_pause_ms = 260 if synthetic_pause_ms is None else synthetic_pause_ms
    parts, cuts = [], []
    cursor = 0
    fade = None
    for start, end in zip(edges[::2], edges[1::2]):
        start, end = int(start), int(end)
        before = (end - start) * _STEP
        if before < 140:
            continue

        # Leave both soft edges intact, with more breathing room at longer breaks.
        keep = min(max_pause_ms, max(115, 60 + before // 3)) // _STEP
        left = start + (keep - 1) // 2
        right = left + (end - start - keep)

        # Require contrast with both neighbours. A swell above the local
        # floor may be a breath. Ignore codec noise already 30 dB below speech.
        nearby = min(np.percentile(power[max(0, start - 50):start], 90),
                     np.percentile(power[end:end + 50], 90))
        floor = np.percentile(power[start:end], 10)
        limit = min(nearby * _QUIET, max(threshold * 0.25, floor * 8))
        removed = 0
        for first, last in _quiet_centres(power, left, right, limit, synthetic_pause_ms is not None):
            if fade is None:
                fade = np.linspace(0, 1, _FRAME, dtype=np.float32)
            a, b = first * _FRAME, last * _FRAME
            parts.append(samples[cursor:a])
            parts.append(samples[a:a + _FRAME] * fade[::-1] + samples[b:b + _FRAME] * fade)
            cursor = b + _FRAME
            removed += (last - first) * _STEP
        if removed:
            cuts.append({'at_ms': start * _STEP, 'before_ms': before, 'after_ms': before - removed})

    if not cuts:
        return samples, []
    parts.append(samples[cursor:])
    return np.concatenate(parts), cuts
