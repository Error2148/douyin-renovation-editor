"""Shorten only the quiet centres of internal narration pauses."""

import numpy as np

from media import RATE


_STEP = 5  # milliseconds
_FRAME = RATE * _STEP // 1000
_QUIET = 0.004  # -24 dB in mean-square power


def tighten(samples: np.ndarray) -> tuple[np.ndarray, list[dict]]:
    """Return mono audio and pause lengths on the original millisecond timeline."""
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

    parts, cuts = [], []
    cursor = 0
    for start, end in zip(edges[::2], edges[1::2]):
        start, end = int(start), int(end)
        before = (end - start) * _STEP
        if before < 140:
            continue

        # Leave both soft edges intact, with more breathing room at longer breaks.
        keep = min(260, max(115, 60 + before // 3)) // _STEP
        left = start + (keep - 1) // 2
        right = left + (end - start - keep)

        # Require contrast with both neighbours. A swell above the local
        # floor may be a breath. Ignore codec noise already 30 dB below speech.
        nearby = min(np.percentile(power[max(0, start - 50):start], 90),
                     np.percentile(power[end:end + 50], 90))
        floor = np.percentile(power[start:end], 10)
        limit = min(nearby * _QUIET, max(threshold * 0.25, floor * 8))
        if power[left - 2:right + 3].max() > limit:
            continue

        if not cuts:
            fade = np.linspace(0, 1, _FRAME, dtype=np.float32)
        a, b = left * _FRAME, right * _FRAME
        parts.append(samples[cursor:a])
        parts.append(samples[a:a + _FRAME] * fade[::-1] + samples[b:b + _FRAME] * fade)
        cursor = b + _FRAME
        cuts.append({'at_ms': start * _STEP, 'before_ms': before, 'after_ms': keep * _STEP})

    if not cuts:
        return samples, []
    parts.append(samples[cursor:])
    return np.concatenate(parts), cuts
