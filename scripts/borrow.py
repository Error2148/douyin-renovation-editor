"""Extract a silent excerpt on the original display clock. Burned-in text stays in the pixels."""

from pathlib import Path
from struct import pack

import av
from av.filter import Graph

from picture import _orient
from scan import Sheet


# FFmpeg display matrices use 16.16 for the axes and 2.30 for the last column.
_IDENTITY = pack('=9i', 1 << 16, 0, 0, 0, 1 << 16, 0, 0, 0, 1 << 30)


def _check_matrix(matrix):
    if matrix is not None and bytes(matrix) != _IDENTITY:
        raise ValueError('原片带旋转、镜像或其他显示变换，请先转正再按原画像素取段')


def _box(width, height, crop):
    if crop is None:
        if width % 2 or height % 2:
            raise ValueError('原画宽高不是偶数，无法整幅取段，请指定偶数宽高的裁框')
        return [0, 0, width, height]
    if not isinstance(crop, (list, tuple)) or len(crop) != 4 or any(type(v) is not int for v in crop):
        raise ValueError('裁框须为四个整数：[左，上，宽，高]，单位为原画像素')
    x, y, w, h = crop
    if w <= 0 or h <= 0 or w % 2 or h % 2:
        raise ValueError('裁框宽高必须是正偶数')
    if x < 0 or y < 0 or x + w > width or y + h > height:
        raise ValueError(f'裁框超出 {width}×{height} 原画，请调整左上角或宽高')
    if w < 504 or h < 896 or w * 10 < width * 7 or h * 10 < height * 7:
        raise ValueError(f'裁剪过多：宽高须各保留 {width}×{height} 原画的至少 70%，且不小于 504×896。'
                         '若仍有烧录文字，请换镜头，不要放大或模糊遮字。')
    return [x, y, w, h]


def _frames(decoded, time_base, first, stop):
    # One frame of lookahead gives the exclusive edge even when the cut ends on a VFR gap.
    previous = None
    for i in range(stop + 1):
        frame = next(decoded, None)
        if frame is None:
            if i < stop:
                raise ValueError(f'取段 [{first}, {stop}) 超出原片，实际只解码到 {i} 帧（从 0 计）')
            if previous.duration <= 0:
                raise ValueError('原片末帧缺少有效时长，不能按平均帧率推算')
            yield i - 1, previous, previous.duration
            return
        if frame.time_base != time_base or frame.pts is None or (previous is not None and frame.pts <= previous.pts):
            raise ValueError(f'原片第 {i} 帧的显示时间戳缺失、重复、倒退或时基改变')
        if i > first:
            yield i - 1, previous, frame.pts - previous.pts
        previous = frame


def _encode(out, source, frames, box, sheet):
    x, y, w, h = box
    width, height, fmt = source.width, source.height, source.pix_fmt
    video = out.add_stream('libx264', rate=source.average_rate or source.guessed_rate,
                           time_base=source.time_base, width=w, height=h,
                           options={'crf': '16', 'preset': 'veryfast', 'a53cc': '0'})
    codec = video.codec_context
    codec.time_base = source.time_base
    if not any(f.name == fmt for f in codec.codec.video_formats):
        raise ValueError(f'取段不支持原片像素格式 {fmt}，请使用可直接编码的原片')
    codec.pix_fmt, codec.sample_aspect_ratio = fmt, 1
    codec.max_b_frames, codec.thread_count = 0, 6
    codec.color_range, codec.colorspace = source.color_range, source.colorspace
    codec.color_primaries, codec.color_trc = source.color_primaries, source.color_trc
    codec.chroma_sample_location = source.chroma_sample_location

    graph = None
    if w != width or h != height:
        # Keep native planes; exact=1 prevents rounding odd origins to the chroma grid.
        graph = Graph()
        graph.threads = 1
        graph.link_nodes(graph.add_buffer(template=source), graph.add('crop', f'{w}:{h}:{x}:{y}:exact=1'),
                         graph.add('buffersink'))

    # x264 can delay packets until flush. Keep only their pending durations, not the frames.
    spans = {}

    def mux(packets):
        for packet in packets:
            packet.duration = spans.pop(packet.pts)
            out.mux(packet)

    origin = None
    for number, frame, span in frames:
        _check_matrix(frame.side_data.get('DISPLAYMATRIX'))
        if frame.is_corrupt or frame.interlaced_frame:
            raise ValueError('原片有损坏帧或隔行画面，无法逐帧取段')
        if frame.width != width or frame.height != height or frame.format.name != fmt:
            raise ValueError('原片分辨率或像素格式发生变化，不能按同一裁框取段')
        if origin is None:
            origin = frame.pts
        pts = frame.pts - origin
        if graph is not None:
            graph.vpush(frame)
            frame = graph.vpull()
        sheet.add(_orient(frame, source, (162, 288)), f'#{number}')
        frame.pts, frame.pict_type = pts, 0
        spans[pts] = span
        mux(video.encode(frame))
    mux(video.encode())
    if spans:
        raise ValueError('编码后缺少源帧，未完成取段')
    return pts + span


def extract(source: Path, stage: Path, first: int, stop: int, crop) -> dict:
    if type(first) is not int or type(stop) is not int or not 0 <= first < stop:
        raise ValueError('帧号须为整数，且 0 ≤ 首帧 < 终止帧（不含终止帧）')
    with av.open(str(source), options={'protocol_whitelist': 'file'}) as src:
        video = next((s for s in src.streams.video if not s.disposition & av.stream.Disposition.attached_pic), None)
        if video is None:
            raise ValueError('原片没有可用的视频轨')
        _check_matrix(video.codec_context.coded_side_data.get('display_matrix'))
        if float(video.metadata.get('rotate', 0)) % 360:
            raise ValueError('原片带旋转标记，请先转正再取段')
        if not 0 < video.width < video.height or (video.sample_aspect_ratio or 1) != 1:
            raise ValueError('只支持方形像素的竖屏原片，不能拉伸画面取段')
        box = _box(video.width, video.height, crop)
        tb = video.time_base
        if not tb or tb <= 0:
            raise ValueError('原片缺少有效的视频时基')
        # Keep the MP4 edit list and the video track on the same exact clock.
        scale = str(tb.denominator)
        options = {'movie_timescale': scale, 'video_track_timescale': scale}
        sheet = Sheet(stage)
        with av.open(str(stage / '取段.mp4'), 'w', container_options=options) as out:
            ticks = _encode(out, video, _frames(src.decode(video), tb, first, stop), box, sheet)
    sheet.flush()
    ms = (ticks * tb.numerator * 1000 + tb.denominator // 2) // tb.denominator
    return {'source': source.name, 'first': first, 'stop': stop, 'crop_xywh': box, 'duration_ms': ms}
