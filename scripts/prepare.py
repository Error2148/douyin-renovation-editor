"""Check an edit plan and optionally write UTF-8 SubRip. Never changes media or drafts."""

import argparse
import json
from pathlib import Path

from media import FPS
from story import validate_story


def clock(ms):
    seconds, millis = divmod(ms, 1000)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours:02}:{minutes:02}:{seconds:02},{millis:03}"


def rows(plan, key):
    entries = plan.get(key)
    if not isinstance(entries, list) or not entries:
        raise ValueError(f"{key} 必须是非空列表")
    for i, item in enumerate(entries, 1):
        if not isinstance(item, list) or len(item) != 4:
            raise ValueError(f"{key} 第 {i} 项应有 4 个字段")
        yield i, item


def milliseconds(value):
    return type(value) is int and value >= 0


def label(value):
    return isinstance(value, str) and bool(value.strip())


def anchor_frames(plan):
    """The visible, half-open frame range of one complete, single-shot explanation."""
    if 'anchor' not in plan:
        return ()
    if 'story' in plan:
        raise ValueError('住户揭晓用 story.answers 对照需求和成品，不用 anchor')
    anchor = plan['anchor']
    if not isinstance(anchor, list) or len(anchor) != 3 or any(type(i) is not int for i in anchor):
        raise ValueError('anchor 需要三个整数 [答句首屏, 答句末屏, 证明它的镜头号]')
    first, last, shot = anchor
    cuts, cues = plan['shots'], plan['cues']
    if not 1 <= first <= last <= len(cues) or not 1 <= shot <= len(cuts):
        raise ValueError('anchor 的首末屏或镜头序号越界，从 1 开始')
    start = cuts[shot - 2][0] if shot > 1 else 0
    end = cuts[shot - 1][0]
    a, b = cues[first - 1][0], cues[last - 1][1]
    left, right = round(a * FPS / 1000), round(b * FPS / 1000)
    if left == right:
        raise ValueError('anchor 答句不足一个输出帧')
    if left < round(start * FPS / 1000) or right > round(end * FPS / 1000):
        text = ''.join(row[3] for row in cues[first - 1:last])
        raise ValueError(f'anchor「{text}」{a}–{b} ms 没有完整落在镜{shot}（{start}–{end} ms）。'
                         '用同一实景说完，缩短话或换能拍清的事，不要拆掉半句来过关。')
    return range(left, right)


def prepare(plan):
    if not isinstance(plan, dict):
        raise ValueError("剪辑单应为 JSON 对象")
    position = 0
    cuts = []
    for i, (end, source, offset, note) in rows(plan, 'shots'):
        if not milliseconds(end) or end <= position or not milliseconds(offset):
            raise ValueError(f"镜头 {i}：结束时间须递增，源入点与结束时间均为非负整数毫秒")
        if not label(source) or not label(note):
            raise ValueError(f"镜头 {i}：缺少来源或画面说明")
        cuts.append(f"{i:02}  {clock(position)} → {clock(end)}  {source} @ {clock(offset)}  {note}")
        position = end

    blocks = []
    previous = 0
    for i, (start, end, kind, text) in rows(plan, 'cues'):
        if not milliseconds(start) or not milliseconds(end) or not previous <= start < end <= position:
            raise ValueError(f"字幕 {i}：请检查整数毫秒、先后顺序、重叠和是否超过片尾 {position} ms")
        if kind not in ('原声', '配音', '仅字') or not label(text):
            raise ValueError(f"字幕 {i}：需要原声、配音或仅字标记及非空文本")
        lines = text.strip().splitlines()
        if len(lines) > 2 or any(not line.strip() for line in lines):
            raise ValueError(f"字幕 {i}：每屏限一至两行，空行会破坏 SRT 分段")
        caption = '\n'.join(lines)
        blocks.append(f"{i}\n{clock(start)} --> {clock(end)}\n{caption}\n\n")
        previous = end
    validate_story(plan)
    anchor_frames(plan)
    return cuts, ''.join(blocks)


def caption_guide(plan, speech_ms):
    cues = plan['cues']
    layout = plan.get('layout')
    if layout is not None and (not isinstance(layout, list) or len(layout) != len(cues)):
        raise ValueError('layout 的行数必须与字幕相同')
    if speech_ms is not None and len(speech_ms) != len(cues):
        raise ValueError('每条字幕都需要提供实测毫秒数，仅字填 0')
    guide = []
    for i, (start, end, kind, text) in enumerate(cues):
        line = f'字幕 {i + 1}  {clock(start)}'
        if layout is not None:
            item = layout[i]
            if not isinstance(item, list) or len(item) != 2 or item[0] not in ('上', '中', '下'):
                raise ValueError(f'字幕 {i + 1}：layout 需要位置（上、中、下）和提色词')
            area, word = item
            if not isinstance(word, str) or word not in text:
                raise ValueError(f'字幕 {i + 1}：提色词必须在句中，不提色用空字符串')
            line += f'  {area}区' + (f'  提色「{word}」' if word else '')
        if speech_ms is not None:
            length = speech_ms[i]
            if length < 0 or (length == 0) != (kind == '仅字'):
                raise ValueError(f'字幕 {i + 1}：语音时长应为正数，且仅字必须填 0')
            if length:
                limit = cues[i + 1][0] if i + 1 < len(cues) else plan['shots'][-1][0]
                gap = limit - start - length
                if gap < 0:
                    raise ValueError(f'字幕 {i + 1}：人声超过下句或片尾 {-gap} ms，请校时')
                line += f'  尾字相对字幕结束 {start + length - end:+d} ms，到下句／片尾 {gap} ms'
        guide.append(line)
    if layout:
        moves = [clock(cues[i][0]) for i in range(1, len(cues))
                 if layout[i][0] != layout[i - 1][0]]
        guide.append(f'字幕换区 {len(moves)} 次' + ('，回看避让位置：' + '、'.join(moves) if moves else ''))
    return guide


def main():
    parser = argparse.ArgumentParser(description='核对主轨时间和独立字幕，可选生成剪映可导入的 SRT')
    parser.add_argument('plan', type=Path)
    parser.add_argument('srt', nargs='?', type=Path)
    parser.add_argument('--speech-ms', nargs='+', type=int, help='逐句实测人声毫秒数，仅字用 0')
    args = parser.parse_args()
    try:
        plan = json.loads(args.plan.read_text(encoding='utf-8-sig'))
        cuts, subtitles = prepare(plan)
        guide = caption_guide(plan, args.speech_ms)
        if args.srt:
            if args.srt.suffix.lower() != '.srt':
                raise ValueError('输出文件需使用 .srt 扩展名')
            with args.srt.open('x', encoding='utf-8', newline='\r\n') as stream:
                stream.write(subtitles)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(*cuts, sep='\n')
    if 'layout' in plan or args.speech_ms is not None:
        print(*guide, sep='\n')
    print(f"{len(cuts)} 段画面，{len(plan['cues'])} 条字幕，时长 {clock(plan['shots'][-1][0])}")
    if args.srt:
        print(f"已写入 {args.srt}")


if __name__ == '__main__':
    main()
