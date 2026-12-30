"""SenseVoiceSmall runs on local PCM only. Recognition is an editorial hint."""

from contextlib import ExitStack, chdir, contextmanager
from functools import cache
from pathlib import Path
import wave

import av
import numpy as np

from media import ROOT

_RATE = 16000
_MODEL = ROOT / 'asr'


def _local(path: Path):
    # Path may already have collapsed the double slash in a URL.
    return not str(path).startswith(('//', '\\\\')) and ':' not in str(path)[len(path.drive):]


@cache
def _engine():
    for name in ('model.int8.onnx', 'tokens.txt'):
        path = _MODEL / name
        if not path.is_file() or not path.stat().st_size:
            raise ValueError(f'缺少 asr/{name}，请重新解压完整技能包')
    try:
        import sherpa_onnx as sherpa
    except (ImportError, OSError) as exc:
        raise ValueError('无法加载本地语音识别引擎，请使用完整的 Windows x64 运行环境') from exc
    with chdir(_MODEL):
        return sherpa.OfflineRecognizer.from_sense_voice(
            model='model.int8.onnx', tokens='tokens.txt', language='zh', use_itn=True,
            provider='cpu', num_threads=2,
        )


class Transcriber:
    """Feed one track in order; token times start at the first audio sample."""

    def __init__(self, span_ms=None):
        self._start = self._seen = 0
        self._end = None
        if span_ms is not None:
            start, end = span_ms
            if not 0 <= start < end:
                raise ValueError('听写区间须满足 0 ≤ 起点 < 终点，单位毫秒')
            self._start = start * _RATE // 1000
            self._end = end * _RATE // 1000
        # Floating-point rematrixing otherwise adds 3 dB to centred stereo speech
        # and clips the resulting PCM16 monitor even when both AAC channels are clean.
        self._converter = av.AudioResampler(format='flt', layout='mono', rate=_RATE,
                                            options={'rematrix_maxval': '1'})
        # A 30s promo and AAC padding fit one utterance. Bound memory for long rushes.
        self._pcm = np.empty(31 * _RATE, dtype=np.float32)
        self._size = 0
        self._offset = self._start
        self._text = []
        self._tokens = []
        self._playback = None

    @classmethod
    @contextmanager
    def recording(cls, wav: Path | None, span_ms=None):
        listener = cls(span_ms)
        if wav is None:
            yield listener
            return
        if not _local(wav) or wav.suffix.lower() != '.wav':
            raise ValueError('回听文件请指定本地 .wav 路径')
        wav.parent.mkdir(parents=True, exist_ok=True)
        with ExitStack() as cleanup:
            target = wav.open('xb')
            cleanup.callback(wav.unlink, missing_ok=True)
            with target, wave.open(target, 'wb') as audio:
                audio.setparams((1, 2, _RATE, 0, 'NONE', 'not compressed'))
                listener._playback = audio
                yield listener
            cleanup.pop_all()

    @property
    def complete(self):
        return self._end is not None and self._seen >= self._end

    def _emit(self, size):
        engine = _engine()
        stream = engine.create_stream()
        samples = self._pcm[:size]
        stream.accept_waveform(_RATE, samples)
        engine.decode_stream(stream)
        result = stream.result
        self._text.append(result.text.strip())
        for t, token in zip(result.timestamps, result.tokens):
            if not token.startswith('<|'):
                self._tokens.append([round(1000 * (self._offset / _RATE + max(0, t))), token])
        if self._playback is not None:
            # Only the consumed prefix is disposable. The quiet-cut tail belongs to the next utterance.
            samples *= 32768
            np.rint(samples, out=samples)
            np.clip(samples, -32768, 32767, out=samples)
            self._playback.writeframesraw(samples.astype('<i2'))
        self._offset += size
        self._size -= size
        if self._size:
            self._pcm[:self._size] = self._pcm[size:size + self._size]

    def push(self, frame):
        for block in self._converter.resample(frame):
            src = np.frombuffer(block.planes[0], dtype=np.float32, count=block.samples)
            if self._end is not None:
                # Trim PCM before recognition: a later occurrence can bias the first.
                left = self._seen
                self._seen += block.samples
                if self._seen <= self._start or left >= self._end:
                    continue
                src = src[max(0, self._start - left):self._end - left]
            while src.size:
                n = min(src.size, self._pcm.size - self._size)
                self._pcm[self._size:self._size + n] = src[:n]
                self._size += n
                src = src[n:]
                if self._size == self._pcm.size:
                    # Cut near a pause in seconds 26–30, not at arbitrary packet edges.
                    windows = self._pcm[26 * _RATE:30 * _RATE].reshape(-1, _RATE // 10)
                    quiet = int(np.einsum('ij,ij->i', windows, windows).argmin())
                    self._emit(26 * _RATE + quiet * (_RATE // 10) + _RATE // 20)

    def finish(self):
        self.push(None)
        if self._end is not None and self._seen <= self._start:
            raise ValueError('听写起点已超出音轨，请核对毫秒数')
        if self._size:
            self._emit(self._size)
        return {'text': ''.join(self._text), 'tokens': self._tokens}


def transcribe(path: Path, span_ms=None, *, wav: Path | None = None) -> dict:
    if not _local(path):
        raise ValueError(f'听写只接受本地文件：{path}')
    with Transcriber.recording(wav, span_ms) as listener, av.open(
            str(path), options={'protocol_whitelist': 'file'}) as source:
        if not source.streams.audio:
            raise ValueError(f'文件没有音轨，无法识别人声：{path}')
        for frame in source.decode(audio=0):
            listener.push(frame)
            if listener.complete:
                break
        return listener.finish()
