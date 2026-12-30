"""MP4 export and a separate, decoded-file verification pass."""

from collections import deque
from contextlib import closing
from fractions import Fraction
import math
import wave

import av
import numpy as np
from PIL import Image

from listen import Transcriber
from media import FPS, HEIGHT, RATE, WIDTH
from motion import Motion
from picture import composites, frames
from prepare import anchor_frames, clock
from retime import action_points
from scan import Sheet
from story import reveal_ms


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
        # At 192 kbps the native AAC encoder overshot full scale on a voiced
        # transient over stereo music, even with a 0.89 peak in the master.
        audio.bit_rate = 320000
        audio_tb = Fraction(1, RATE)
        pos = 0
        count = round(plan['shots'][-1][0] * FPS / 1000)
        motion = Motion(plan)
        with closing(frames(plan, base, motion=motion)) as images:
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
    return motion.finish()


def _marks(plan, n):
    # Include the last and first actual frames around every cut, not just midpoints.
    points = {0, n - 1}
    for item in action_points(plan):
        hit = item['frame']
        points.update(range(max(0, hit - 2), min(n, hit + 3)))
        points.add(round(item['cue_end_ms'] * FPS / 1000) - 1)
    for row in plan['cues'] + plan.get('titles', []):
        points.add(round((row[0] + row[1]) * FPS / 2000))
    for spec in plan.get('stickers', []):
        points.add(round((spec['start_ms'] + spec['duration_ms'] / 2) * FPS / 1000))
    start = 0
    story = plan.get('story')
    screens = {row[0] for row in plan.get('screens', [])}
    for index, (end, *_) in enumerate(plan['shots'], 1):
        stop = round(end * FPS / 1000)
        if start:
            points.update((start - 1, start))
        if index in screens:
            points.update(range(start, stop))
        elif story and (index in (story['problem_shot'], story['visit_shot']) or index >= story['reveal_shot']):
            # See the subject arrive, act, and leave. Sample the walk even when it is a single long take.
            step = max(1, min(FPS // 2, (stop - start) // 3))
            points.update(range(start + step, stop, step))
        if not any(start < p < stop - 1 for p in points):
            points.add((start + stop) // 2)
        start = stop
    return points


def preview(plan, base, folder, *, voices=None):
    """Review overlays, cuts and spoken action words on the same source clock."""
    n = round(plan['shots'][-1][0] * FPS / 1000)
    words = {}
    if voices:
        for first, take in voices.items():
            start = plan['cues'][first - 1][0]
            for ms, token in take.tokens:
                if not any(c.isalnum() for c in token):
                    continue
                # The frame on screen at the recognized time, not the nearest subtitle change.
                tick = (start + ms) * FPS // 1000
                if tick < n:
                    words[tick] = words.get(tick, '') + token.strip()
    if words:
        spoken = Sheet(folder / '字音')
    story = plan.get('story')
    route = None
    span = anchor_frames(plan)
    if span:
        # Six evenly spaced, uncaptioned views including the first and final visible frames.
        anchor = Sheet(folder / '只看答句')
        focus = {span[round(i * (len(span) - 1) / 5)] for i in range(6)}
    if story:
        problem = Sheet(folder / '只看旧况')
        visit = Sheet(folder / '只看接手')
        result = Sheet(folder / '只看成屋')
        reveal = story['reveal_shot']
        # Keep the whole progression from the first visit up to the card or reveal.
        visit_start = story['visit_shot']
        visit_stop = reveal - int('bridge' in story)
        reveal_frame = round(reveal_ms(plan) * FPS / 1000)
        # Keep the first impression separate, even on a single long walk-through.
        first_stop = min(reveal_frame + FPS, round(plan['shots'][reveal - 1][0] * FPS / 1000))
        # Someone finishing the last line can miss the opening pose, even the entire first shot.
        glance = min(reveal_frame + FPS // 2, n - 1)

        # Reuse the uncaptioned pass. Compare the problem, visit and actual reply
        # against each distinct answer shot, even if several claims point to it.
        comparison = Sheet(folder / '前后对看')
        ends = [0, *(round(row[0] * FPS / 1000) for row in plan['shots'])]

        def middle(shot):
            return (ends[shot - 1] + ends[shot]) // 2

        a, b = plan['cues'][story['reply'] - 1][:2]
        setup = [('旧况', middle(story['problem_shot'])), ('接手', middle(visit_start)),
                 ('回应', (round(a * FPS / 1000) + round(b * FPS / 1000)) // 2)]
        setup_tiles = dict.fromkeys(tick for _, tick in setup)
        answers = {shot: (ends[shot - 1], middle(shot), ends[shot] - 1)
                   for shot in {idx for _, idx in story['answers']}}
    elif len(plan['shots']) > 1:
        # One unprompted glance per shot. Never borrow the following shot for a short cut.
        route = Sheet(folder / '只看现场')
        route_frames = set()
        start = 0
        for end, *_ in plan['shots']:
            stop = round(end * FPS / 1000)
            route_frames.add(min(start + FPS // 2, stop - 1))
            start = stop
    repeats = {}

    def reuse(shot, index):
        if shot not in repeats:
            repeats[shot] = [index, 0]
        repeats[shot][1] += 1

    # One six-cell row straddles a cut. Shift at film ends, never pad with repeated frames.
    stops = {min(n, max(6, round(end * FPS / 1000) + 3)) for end, *_ in plan['shots'][:-1]}
    edges = {i for stop in stops for i in range(max(0, stop - 6), stop)}
    if edges:
        joins = Sheet(folder / '接点')
        recent = deque(maxlen=6)

    def bare(shot, i, image):
        show_problem = story and shot == story['problem_shot']
        show_visit = story and visit_start <= shot < visit_stop
        show_result = story and shot >= reveal
        show_route = route is not None and i in route_frames
        show_anchor = span and i in focus
        if not (show_problem or show_visit or show_result or show_route or show_anchor or i in edges or i in words
                or (story and i in setup_tiles)):
            return
        tile = Sheet.tile(image)
        if show_anchor:
            anchor.add(tile, f'镜{shot}  帧{i}')
        if show_route:
            route.add(tile, f'镜{shot}  帧{i}')
        if story and i in setup_tiles:
            setup_tiles[i] = tile
        if show_problem:
            problem.add(tile, f'帧{i}')
        if show_visit:
            visit.add(tile, f'镜{shot}  帧{i}')
        if show_result:
            if shot in answers and i in answers[shot]:
                if i == answers[shot][0]:
                    for label, tick in setup:
                        comparison.add(setup_tiles[tick], f'{label}  帧{tick}')
                for label, tick in zip(('首', '中', '尾'), answers[shot]):
                    if tick == i:
                        comparison.add(tile, f'镜{shot} {label}  帧{i}')
            if i == glance:
                image.resize((WIDTH // 2, HEIGHT // 2), Image.Resampling.BILINEAR).save(folder / '抬眼.jpg', quality=91)
            elapsed = round((i - reveal_frame) * 1000 / FPS)
            result.add(tile, f'帧{i}  +{elapsed}ms')
            if i == first_stop - 1:
                result.flush()
        if i in words:
            spoken.add(tile, f'帧{i}  {words[i]}')
        if i not in edges:
            return
        recent.append((tile, f'镜{shot}  帧{i}'))
        if i + 1 in stops:
            # Neighbouring cuts can share frames. Retain thumbnails, not full canvases.
            for tile, label in recent:
                joins.add(tile, label)

    def sample_points(layers):
        # Work from validated, rounded spans, including the hold of accumulated lines.
        points = _marks(plan, n)
        if span:
            anchor.folder.mkdir()
            points.update(focus)
        if story:
            problem.folder.mkdir()
            visit.folder.mkdir()
            result.folder.mkdir()
            comparison.folder.mkdir()
            points.update(setup_tiles)
            for triplet in answers.values():
                points.update(triplet)
            first = round(plan['shots'][visit_start - 2][0] * FPS / 1000) if visit_start > 1 else 0
            stop = round(plan['shots'][visit_stop - 2][0] * FPS / 1000)
            points.update(range(first, stop, FPS // 6))
            points.update(range(reveal_frame, first_stop, 2))
            points.update((first_stop - 1, glance))
        elif route is not None:
            route.folder.mkdir()
            points.update(route_frames)
        if words:
            spoken.folder.mkdir()
            points.update(words)
        if edges:
            joins.folder.mkdir()
            points.update(edges)
        for first, stop, _ in layers:
            points.update(range(first, stop, FPS // 5))
            points.add(stop - 1)
        return points

    sheet = Sheet(folder)
    with closing(composites(plan, base, sample_points=sample_points, on_reuse=reuse,
                            before_layers=bare if story or edges or words or span else None)) as images:
        for index, image in images:
            sheet.add(image, f'{index}  {clock(round(index * 1000 / FPS))[3:].replace(",", ".")}')
    sheet.flush()
    if repeats:
        detail = '，'.join(f'镜{shot} 多用{count}帧（首帧{index}）' for shot, (index, count) in repeats.items())
        print(f'实拍源帧复用｜{detail}。对照倍速和慢放延长，区分原片帧率转换与连续慢放。')
    if span:
        anchor.flush()
        print('只看答句/001.jpg｜先盖住解说看这排原画。第一眼能指出两样东西的关系或看完动作吗？'
              '再看封面，观众等的正是这一下吗？不符就换题，不靠另一户补证。')
    if story:
        problem.flush()
        visit.flush()
        result.flush()
        comparison.flush()
        print(f'只看旧况 {problem.page - 1} 页｜哪一处真会影响这家人住进去？和盲读者说的麻烦对得上吗？')
        print(f'只看接手 {visit.page - 1} 页｜从镜{visit_start}到镜{visit_stop - 1}。'
              '人有没有突然换位？工具离开后，原处是否还留着轮廓？哪一下看得出在帮这户办事？')
        print(f'抬眼.jpg｜亮相后 {round((glance - reveal_frame) * 1000 / FPS)} ms（帧{glance}）。'
              '先单看这张，刚读完最后一行，还看得出主角吗？')
        print(f'只看成屋 {result.page - 1} 页｜再看 001.jpg（帧{reveal_frame}–{first_stop - 1}）和后续。'
              '标出主体完整可辨的起止帧，不能用整镜时长代替。')
        print(f'前后对看 {comparison.page - 1} 页｜盲看后再开。每行：旧况、接手、说出回应时、'
              '对应成屋镜头的首中尾。换了房间吗？看见风格还是证实了用法？一句要两样、只拍到一样就改题。')
    elif route is not None:
        route.flush()
        print(f'只看现场 {route.page - 1} 页｜先不给片名。每镜半秒后看一眼，短镜看末帧。'
              '认出谁，跟她看了哪儿？需要读完字幕再回头找的物件，不能拿来出题。')
    if words:
        spoken.flush()
        print(f'字音 {spoken.page - 1} 页｜干声识别字和当时的底片。核对动词说出口时手在干什么，开和关不能说反。')
    if edges:
        joins.flush()
        print(f'接点 {joins.page - 1} 页｜每行看镜号交界处的连续帧，未加本次字幕。人或手突然换位置，回看原片。')
    print(f'试排 {sheet.page - 1} 页｜逐页看人脸、手和物件经过字区的全过程；每格为成片帧号和时间。')


class _RevealAudio:
    """Measure only decoded samples inside the reveal, excluding AAC padding."""

    def __init__(self, start_ms, end_ms):
        self.start = start_ms * RATE // 1000
        self.stop = end_ms * RATE // 1000
        self.energy = self.intro_energy = 0.0
        self.total = self.active = self.quiet = self.longest = 0

    def push(self, data, offset, energy):
        first = max(0, self.start - offset)
        if first >= data.shape[1]:
            self.intro_energy += energy
            return
        if first:
            head = data[:, :first]
            self.intro_energy += np.einsum('ij,ij->', head, head, dtype=np.float64)
        stop = min(data.shape[1], self.stop - offset)
        if first >= stop:
            return
        if first or stop != data.shape[1]:
            part = data[:, first:stop]
            energy = np.einsum('ij,ij->', part, part, dtype=np.float64)
        self.energy += energy
        length = stop - first
        self.total += length
        # Per decoded AAC block, -60 dBFS RMS. A click or codec ringing at
        # the cut must not vouch for music throughout an otherwise mute tail.
        if energy <= 2 * length * 1e-6:
            self.quiet += length
            self.longest = max(self.longest, self.quiet)
        else:
            self.active += length
            self.quiet = 0

    def finish(self, warnings):
        if not self.total or self.active * 5 < self.total or self.longest >= RATE:
            raise ValueError(f'揭晓段（{self.start / RATE:.2f} 秒起）静音或长时间无声，请检查揭晓音乐')
        quiet_ms = round(self.longest * 1000 / RATE)
        if quiet_ms >= 400:
            warnings.append(f'揭晓段连续近静音 {quiet_ms} 毫秒，请复听音乐衔接')
        level = 10 * math.log10(self.energy / (2 * self.total))
        intro = 10 * math.log10(self.intro_energy / (2 * self.start)) if self.intro_energy else None
        return {'start_ms': round(self.start * 1000 / RATE), 'decoded_samples': self.total,
                'rms_dbfs': round(level, 2), 'intro_rms_dbfs': round(intro, 2) if intro is not None else None,
                'change_db': round(level - intro, 2) if intro is not None else None,
                'max_silent_ms': quiet_ms, 'active_ratio': round(self.active / self.total, 3)}


def inspect(path, plan, screening):
    with Transcriber.recording(path.parent / '回听.wav') as readback:
        return _inspect(path, plan, readback, screening)


def _inspect(path, plan, readback, screening):
    ms = plan['shots'][-1][0]
    expected = round(ms * FPS / 1000)
    review = Sheet(path.parent)
    points = _marks(plan, expected)
    if screening:
        comparison = Sheet(path.parent / '话画对照')
        comparison.folder.mkdir()
    motion = Motion(plan, decoded=True)
    start = reveal_ms(plan)
    reveal = _RevealAudio(start, ms) if start is not None else None
    count = samples = 0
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
                if count >= expected:
                    raise ValueError(f'成片画面超出剪辑单的 {expected} 帧')
                if abs(frame.time - count / FPS) > .001:
                    raise ValueError(f'成片第 {count + 1} 帧时间戳异常')
                if count in points or count in screening:
                    tile = frame.to_image(width=162, height=288)
                    if count in points:
                        review.add(tile, clock(round(count * 1000 / FPS))[3:].replace(',', '.'))
                    if count in screening:
                        comparison.add(tile, screening[count])
                # Borrow Y with its codec stride; no full-frame RGB conversion.
                y = frame.planes[0]
                canvas = Image.frombuffer('L', (WIDTH, HEIGHT), y, 'raw', 'L', y.line_size, 1)
                motion.push(canvas, count)
                count += 1
            else:
                if abs(frame.time - samples / RATE) > .001:
                    raise ValueError('成片音频时间戳不连续')
                readback.push(frame)
                data = frame.to_ndarray()
                peak = max(peak, float(data.max()), -float(data.min()))
                block_energy = np.einsum('ij,ij->', data, data, dtype=np.float64)
                energy += block_energy
                if reveal is not None:
                    reveal.push(data, samples, block_energy)
                samples += frame.samples
        if count != expected or abs(samples - ms * RATE // 1000) > 1024:
            raise ValueError(f'音画长度不符：{count}/{expected} 帧，音频 {samples} 采样，目标 {ms} 毫秒')
        if not math.isfinite(energy) or peak < 1e-5:
            raise ValueError('成片无有效声音，请回看素材和剪辑单')
        if peak >= 1:
            warnings.append('AAC 解码峰值达到满幅，请复听尖峰处')
    review.flush()
    if screening:
        comparison.flush()
    picture = motion.finish()
    warnings.extend(picture['warnings'])
    reveal_audio = reveal.finish(warnings) if reveal is not None else None
    return {'duration_ms': ms, 'frames': count, 'fps': FPS, 'size': [WIDTH, HEIGHT],
            'motion': picture, 'reveal_audio': reveal_audio, 'readback': readback.finish()['text'],
            'sample_rate': RATE, 'decoded_samples': samples,
            'peak_dbfs': round(20 * math.log10(peak), 2),
            'rms_dbfs': round(10 * math.log10(energy / (2 * samples)), 2), 'warnings': warnings}
