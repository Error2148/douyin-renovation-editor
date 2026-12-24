"""MP4 export and a separate, decoded-file verification pass."""

from contextlib import closing
from fractions import Fraction
import math
import wave

import av
import numpy as np

from listen import Transcriber
from media import FPS, HEIGHT, RATE, WIDTH
from picture import frames
from prepare import clock
from scan import Sheet


def pcm(path, data):
    with wave.open(str(path), 'wb') as out:
        out.setnchannels(data.shape[0])
        out.setsampwidth(2)
        out.setframerate(RATE)
        for start in range(0, data.shape[1], RATE):
            samples = data[:, start:start + RATE].T
            out.writeframesraw((samples.clip(-1, 1) * 32767).astype('<i2').tobytes())


def encode(path, plan, base, track):
    with av.open(str(path), mode='w', format='mp4', options={'movflags': '+faststart'}) as out:
        video = out.add_stream('libx264', rate=FPS)
        video.width, video.height, video.pix_fmt = WIDTH, HEIGHT, 'yuv420p'
        video.options = {'crf': '18', 'preset': 'veryfast'}
        video.codec_context.thread_count = 6
        video.codec_context.max_b_frames = 0
        audio = out.add_stream('aac', rate=RATE)
        audio.layout = 'stereo'
        audio.bit_rate = 192000
        audio_tb = Fraction(1, RATE)
        pos = 0
        count = round(plan['shots'][-1][0] * FPS / 1000)
        with closing(frames(plan, base)) as images:
            for i, frame in enumerate(images, 1):
                out.mux(video.encode(frame))
                deadline = track.shape[1] if i == count else i * RATE // FPS
                while pos < deadline:
                    data = np.ascontiguousarray(track[:, pos:pos + 1024])
                    block = av.AudioFrame.from_ndarray(data, format='fltp', layout='stereo')
                    block.pts, block.time_base, block.sample_rate = pos, audio_tb, RATE
                    out.mux(audio.encode(block))
                    pos += block.samples
        out.mux(video.encode())
        out.mux(audio.encode())


def _marks(plan, n):
    # Review every line, every title/sticker and every cut not already covered.
    points = {0, n - 1}
    for row in plan['cues'] + plan.get('titles', []):
        points.add(round((row[0] + row[1]) * FPS / 2000))
    for spec in plan.get('stickers', []):
        points.add(round((spec['start_ms'] + spec['duration_ms'] / 2) * FPS / 1000))
    start = 0
    for end, *_ in plan['shots']:
        stop = round(end * FPS / 1000)
        if not any(start < p < stop - 1 for p in points):
            points.add((start + stop) // 2)
        start = stop
    return points


def inspect(path, plan):
    ms = plan['shots'][-1][0]
    expected = round(ms * FPS / 1000)
    review = Sheet(path.parent)
    readback = Transcriber()
    points = _marks(plan, expected)
    count = samples = flat = 0
    peak = energy = 0.0
    warnings = []
    with av.open(str(path), options={'protocol_whitelist': 'file'}) as movie:
        if len(movie.streams.video) != 1 or len(movie.streams.audio) != 1:
            raise ValueError('成片需要一轨画面和一轨声音')
        v, a = movie.streams.video[0], movie.streams.audio[0]
        if (v.width, v.height, v.average_rate, a.rate, a.channels) != (WIDTH, HEIGHT, FPS, RATE, 2):
            raise ValueError('导出规格错误，请检查视频、帧率、音轨和声道')
        for frame in movie.decode(v, a):
            if isinstance(frame, av.VideoFrame):
                if abs(frame.time - count / FPS) > .001:
                    raise ValueError(f'成片第 {count + 1} 帧时间戳异常')
                if count in points:
                    review.add(frame.to_image(width=162, height=288), clock(round(count * 1000 / FPS))[3:].replace(',', '.'))
                # Sample the Y plane directly; no full-frame RGB conversion for QC.
                y = frame.planes[0]
                pixels = np.frombuffer(y, dtype=np.uint8).reshape(-1, y.line_size)[:HEIGHT:16, :WIDTH:16]
                flat = flat + 1 if pixels.max() < 24 else 0
                if flat == 3:
                    warnings.append(f'约 {frame.time:.2f} 秒处有连续黑帧，请回看')
                count += 1
            else:
                if abs(frame.time - samples / RATE) > .001:
                    raise ValueError('成片音频时间戳不连续')
                readback.push(frame)
                data = frame.to_ndarray()
                peak = max(peak, float(data.max()), -float(data.min()))
                energy += np.einsum('ij,ij->', data, data, dtype=np.float64)
                samples += frame.samples
        if count != expected or abs(samples - ms * RATE // 1000) > 1024:
            raise ValueError(f'音画长度不符：{count}/{expected} 帧，音频 {samples} 采样，目标 {ms} 毫秒')
        if flat == count or not math.isfinite(energy) or peak < 1e-5:
            raise ValueError('成片无画面或声音，请回看素材和剪辑单')
        if peak >= 1:
            warnings.append('AAC 解码峰值达到满幅，请复听尖峰处')
    review.flush()
    return {'duration_ms': ms, 'frames': count, 'fps': FPS, 'size': [WIDTH, HEIGHT],
            'readback': readback.finish()['text'],
            'sample_rate': RATE, 'decoded_samples': samples,
            'peak_dbfs': round(20 * math.log10(peak), 2),
            'rms_dbfs': round(10 * math.log10(energy / (2 * samples)), 2), 'warnings': warnings}
