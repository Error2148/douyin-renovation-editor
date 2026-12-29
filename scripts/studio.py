"""Local edit runner. The host AI supplies the editorial decisions in plan.json."""

import argparse
from contextlib import contextmanager
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import perf_counter

from media import ROOT, media_files, prepare_workspace, shots
from prepare import caption_guide, prepare


@contextmanager
def _output(folder, name):
    folder.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=folder, prefix='.制作中-') as tmp:
        stage = Path(tmp)
        yield stage
        target = folder / name
        part = 1
        while target.exists():
            part += 1
            target = folder / f'{name}-{part:02}'
        stage.rename(target)
        print(f'输出：{target}')


def _save_json(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')


def _timing(plan, voices):
    lines = []
    cues = plan['cues']
    for i, take in voices.items():
        start, end = cues[i - 1][0], cues[take.last - 1][1]
        limit = cues[take.last][0] if take.last < len(cues) else plan['shots'][-1][0]
        room = limit - start - take.duration_ms
        label = '超时，需修改' if room < 0 else '可用'
        saved = sum(p['before_ms'] - p['after_ms'] for p in take.pauses)
        readings = plan.get('narration', {}).get('readings', {})
        text = ''.join(readings.get(str(n), cues[n - 1][3]).replace('\n', '')
                       for n in range(i, take.last + 1))
        rate = sum(c.isalnum() for c in text) * 1000 / take.duration_ms
        print(f'字幕 {i}–{take.last}  {take.duration_ms} ms  收短 {len(take.pauses)} 处共 {saved} ms  '
              f'距下一段/片尾 {room:+d} ms  {label}')
        print(f'只看口播稿（估计 {rate:.2f} 字/秒，不含上栏和封面）｜{text}')
        lines.append({'cue': i, 'last_cue': take.last, 'duration_ms': take.duration_ms,
                      'gap_ms': room, 'end_minus_caption_ms': start + take.duration_ms - end,
                      'pauses': take.pauses})
    return lines


def _load(path):
    # Narration changes the working timeline in place. Keep the actual input, not
    # a later read of a file that may have changed during synthesis or encoding.
    source = path.read_bytes()
    plan = json.loads(source.decode('utf-8-sig'))
    prepare(plan)
    caption_guide(plan, None)
    allowed = {'说明', 'shots', 'speeds', 'cues', 'layout', 'titles', 'stickers', 'narration', 'music', 'sounds', 'mix', 'story', 'actions'}
    if plan.keys() - allowed:
        raise ValueError('无法识别的剪辑字段：' + ', '.join(plan.keys() - allowed))
    if 'mix' in plan and {'sounds', 'narration', 'music'} & plan.keys():
        raise ValueError('mix 是已合成的完整声音，请移除 sounds、music 和 narration')
    shots(plan, path.parent)
    return plan, source


def _rhythm(plan):
    """Describe the actual edit, not an automatic verdict on its style."""
    from itertools import pairwise
    from statistics import median

    cuts = [0, *(shot[0] for shot in plan['shots'])]
    durations = (end - start for start, end in pairwise(cuts))
    cues = plan['cues']
    chars = (sum(c.isalnum() for c in row[3]) for row in cues)
    layout = plan.get('layout')
    changes = sum(a[0] != b[0] for a, b in pairwise(layout)) if layout else 0
    lower_share = 1.0
    if layout:
        visible = sum(end - start for start, end, *_ in cues)
        lower = sum(cue[1] - cue[0] for cue, (area, _) in zip(cues, layout) if area == '下')
        lower_share = lower / visible
    speeds = plan.get('speeds') or (1,)
    print(f'本版节奏｜{len(cuts) - 1} 镜，中位镜长 {median(durations) / 1000:.2f} 秒，'
          f'速度 {min(speeds):.2f}–{max(speeds):.2f} 倍；'
          f'{len(cues)} 屏，中位 {median(chars):g} 字，下区 {lower_share:.0%}，换区 {changes} 次，'
          f'末屏后 {(cuts[-1] - cues[-1][1]) / 1000:.2f} 秒')
    if min(speeds) < 1:
        extra = {i: round((cuts[i] - cuts[i - 1]) * (1 - speed))
                 for i, speed in enumerate(speeds, 1) if speed < 1 and plan['shots'][i - 1][1] != '@bridge'}
        total = sum(extra.values())
        if total:
            detail = '、'.join(f'第{i}镜 +{ms} ms' for i, ms in extra.items() if ms)
            print(f'慢放延长 {total} ms｜{detail}。核对实拍换帧，勿靠重复帧装下口播。')


def _story_readthrough(folder, plan):
    """Give a cold reader only the audience's words, with and without the host's reply."""
    readings = plan.get('narration', {}).get('readings', {})
    spoken = any(row[2] != '仅字' for row in plan['cues'])
    # Keep cue numbers intact. A silent insert is a boundary, not part of the voice track.
    lines = []
    for i, (_, _, kind, text) in enumerate(plan['cues'], 1):
        if kind == '配音':
            text = readings.get(str(i), text)
        elif spoken and kind == '仅字':
            text = ''
        lines.append(text)
    full = ''.join(lines)
    # A single spoken reply can span multiple screens. Keep the client's claims in both versions.
    story = plan['story']
    first = story['reply'] - 1
    stop = first + 1
    claims = {i - 1 for i, _ in story.get('answers', ())}
    if 'needs' in story:
        a, b = story['needs']
        claims.update(range(a - 1, b))

    def joins(i):
        return (plan['cues'][i][2] == plan['cues'][i + 1][2]
                and lines[i].rstrip().endswith(('，', ',', '：', ':', '、', '；', ';', '——')))

    while first > story.get('opening_end', 0) and first - 1 not in claims and joins(first - 1):
        first -= 1
    while stop < story.get('bridge', len(lines) + 1) - 1 and stop not in claims and joins(stop - 1):
        stop += 1
    del lines[first:stop]
    _save_json(folder / '盲读.json', {'正片': full, '少一句': ''.join(lines)})
    mode = '只读原声和配音，略去仅字' if spoken else '纯文字故事，按屏读'
    print(f'盲读｜{mode}。对照稿去掉第 {first + 1}–{stop} 屏。只给陌生读者「正片」。'
          '先记最想看什么、从哪一句想划走。别提示成屋画面。再问难在哪儿、她为什么肯接、接着做了什么。'
          '再读「少一句」。只缺一句客套话、接单通知或设计建议，人物的决定和来由没少，重写回应。')


def _save_timeline(folder, plan):
    _, srt = prepare(plan)
    _save_json(folder / '剪辑单.json', plan)
    (folder / '字幕.srt').write_text(srt, encoding='utf-8-sig', newline='\r\n')
    _rhythm(plan)
    story = plan.get('story')
    cues = plan['cues']
    if story:
        from story import evidence
        proof = evidence(plan)
        print(f"住户故事｜{proof['basis']}")
        print('接话对读｜先不看成品。哪里难住了这家人？要求说完，谁在反应，谁接下了这件事？'
              '如果反应镜里还在列要求，核对最后几个字和画面，别让包袱过去了才接话。')
    elif len(plan['shots']) > 1:
        print('逐镜对读｜只听口播能分清哪户是举例、哪户是委托吗？'
              '看见成果时，能说出客户得到了什么，还是只听到他来找人？')
    if len(plan['shots']) > 1:
        start = cursor = 0
        empty = '无对应台词或字幕' if story else '无对应口播'
        for index, (end, source, _, note) in enumerate(plan['shots'], 1):
            if story and (index == story['reveal_shot'] or source == '@bridge'):
                break
            while cursor < len(cues) and cues[cursor][1] <= start:
                cursor += 1
            lines = []
            for j in range(cursor, len(cues)):
                a, b, kind, text = cues[j]
                if a >= end:
                    break
                if not story and kind == '仅字':
                    continue
                if kind != '仅字' and a < start:
                    print(f'跨镜口播｜「{text}」在镜{index}入画前 {start - a} ms 已起句。'
                          '若在指人或地点，核对说到那个词时是否还在别处。')
                if story:
                    role = '·回应' if j + 1 == story['reply'] else ''
                    text = f'第{j + 1}屏{kind}{role} {text}'
                lines.append(f'{max(start, a)}–{min(end, b)} {text}')
            if story:
                if index == story['problem_shot']:
                    note = '旧况：' + note
                elif index == story['visit_shot']:
                    note = '接手：' + note
            print(f'镜{index} {start}–{end} ms｜{note}｜' + ('；'.join(lines) or empty))
            start = end
    for a, b, _, title, _ in plan.get('titles', []):
        heard = ''.join(text for x, y, kind, text in plan['cues']
                        if x < b and y > a and kind != '仅字')
        if heard:
            print(f'双线核对 {a}–{b} ms｜另读「{title}」时，正在说「{heard}」；'
                  '两边若要观众关注不同的事，把关键条件讲进正文。')
    if story:
        hook = ''.join(text for a, _, _, text in cues if a < 5000)
        print(f'前五秒起句｜{hook}（哪句就能让人等下去？关键反差要趁早说。）')
        response = proof['reply']
        print(f"小情怎么接这件事？{response['at_ms']}–{response['until_ms']} ms｜{response['text']}")
        if '\n' in response['text']:
            print('回应的几行同时出现。若后半句是新的决定，拆开随话出字，别提前揭底再等黑卡。')
        print('把成屋遮住，回查这句：能从委托或现场知道她为什么这样做吗？'
              '只看到成屋用了什么，不能倒推她选它的理由。')
        bridge = plan['story'].get('bridge')
        needs = plan['story'].get('needs')
        if needs:
            reply = ''.join(row[3] for row in cues[needs[1]:bridge - 1 if bridge else None])
            print('列完要求到过门或亮相｜' + (reply or '直接过门，回看前面的回应能否接住这些要求。'))
        if bridge:
            first, last = plan['cues'][bridge - 1][0], plan['cues'][-1][0]
            print(f"过门 {proof['reveal_ms'] - first} ms，整卡读全 {proof['reveal_ms'] - last} ms，"
                  f"成品 {proof['result_ms']} ms。过门抢戏就减句或直切。")
        print(f"从 {proof['reveal_ms']} ms 起留 {proof['result_ms']} ms 看成品，逐项回看：")
        for answer in proof['answers']:
            a, b = plan['cues'][answer['cue'] - 1][:2]
            seen = []
            start = 0
            for end, _, _, note in plan['shots']:
                if start >= b:
                    break
                if end > a:
                    seen.append(f"{max(a, start)}–{min(b, end)} ms {note}")
                start = end
            print(f"  说「{answer['claim']}」时：{'；'.join(seen)}")
            print(f"  揭晓 {answer['start_ms']}–{answer['end_ms']} ms：{answer['note']}")


def _audition(base, voices, plan, timing):
    import numpy as np
    from output import pcm

    if not voices:
        print('无独立配音；原声或完整总混随成片检查。')
        return
    over = any(row['gap_ms'] < 0 for row in timing)
    with _output(base, '试音') as folder:
        for index, take in voices.items():
            data = take.samples
            peak = float(np.max(np.abs(data)))
            name = f'{index:02}' if index == take.last else f'{index:02}-{take.last:02}'
            pcm(folder / f'{name}.wav', (data / max(peak / 0.85, 0.01))[None, :])
        _save_json(folder / '配音.json', timing)
        if not over:
            _save_timeline(folder, plan)
    if over:
        raise ValueError('超时段已完整输出供试听，请缩稿或调整时间，不能直接渲染')


def _run(action, path):
    from output import encode, inspect, pcm, preview
    from retime import action_points
    from sound import mixdown, story_tracks
    from voice import narrate

    start = perf_counter()
    plan, source = _load(path)
    base = path.parent
    voices = narrate(plan, base, base / '.配音缓存', measure=action == 'voice')
    if 'story' in plan:
        from story import validate_story
        validate_story(plan)
    timing = _timing(plan, voices)
    if action == 'voice':
        _audition(base, voices, plan, timing)
    # Keep a failed audition available for editing, but never export a late prompt.
    actions = list(action_points(plan))
    for item in actions:
        cue, shot = item['cue'], item['shot']
        begin = plan['shots'][shot - 2][0] if shot > 1 else 0
        a, b, _, text = plan['cues'][cue - 1]
        overlap = max(0, b - max(begin, a))
        print(f"动作｜字幕 {cue} 说完后 {item['lead_ms']} ms，镜头 {shot} "
              f"原片 {item['source_ms']} ms → 成片 {item['at_ms']} ms，复核首次动作和前后帧")
        print(f'  「{text}」与动作镜头同屏 {overlap} ms：{plan["shots"][shot - 1][3]}')
        if not overlap:
            print('  提示全在上镜：已给过同一对象吗？若只见转场背影，保留更早的实拍起手或改写引子。')
    if action == 'voice':
        if 'story' in plan:
            from story import reveal_ms
            cut, total = reveal_ms(plan), plan['shots'][-1][0]
            bed, a, song, b = story_tracks(plan['music'], base, cut, total)
            print(f'同批选曲核对｜讲述 {bed.name} {a}–{a + cut} ms；亮相 {song.name} {b}–{b + total - cut} ms')
        with _output(base, '试排') as folder:
            (folder / '原计划.json').write_bytes(source)
            if 'story' in plan:
                _story_readthrough(folder, plan)
            if 'mix' not in plan and (voices or 'music' in plan or plan.get('sounds')
                                      or any(row[2] == '原声' for row in plan['cues'])):
                pcm(folder / '混音试听.wav', mixdown(plan, base, voices))
                print('混音试听.wav｜对照干声看首字、金额、否定词和尾字，再听音乐接进成屋的那一拍。')
            preview(plan, base, folder, voices=voices)
        return
    track = mixdown(plan, base, voices)
    mixed = perf_counter()
    handoff = action == 'handoff'
    with _output(base, '剪映交接' if handoff else '成片') as stage:
        movie = stage / ('无字底片.mp4' if handoff else '推广片.mp4')
        image_plan = dict(plan, cues=[], layout=[], titles=[], stickers=[]) if handoff else plan
        source_motion = encode(movie, image_plan, base, track)
        encoded = perf_counter()
        result = inspect(movie, plan)
        result['source_motion'] = source_motion
        if actions:
            result['actions'] = actions
        result['warnings'].extend(source_motion['warnings'])
        if 'story' in plan:
            from story import evidence
            result['story'] = evidence(plan)
        result.update(speech=timing, shots=len(plan['shots']), captions=len(plan['cues']),
                      seconds={'audio': round(mixed - start, 2), 'video': round(encoded - mixed, 2),
                               'inspect': round(perf_counter() - encoded, 2)})
        _save_json(stage / '验片.json', result)
        (stage / '原计划.json').write_bytes(source)
        _save_timeline(stage, plan)
        pcm(stage / '总混.wav', track)
        print(f"已解码核对 {result['frames']} 帧，{result['duration_ms'] / 1000:g} 秒，"
              f"峰值 {result['peak_dbfs']} dBFS。请看审片图并复听。")
        print('机器回听（可能有同音误识）：' + (result['readback'] or '未辨出普通话'))
        for warning in result['warnings']:
            print('需检查：' + warning)


def _start():
    workspace = ROOT / '小情工作区'
    prepare_workspace(workspace)
    print('星钻修缮小情｜本机照片和视频（按文件格式统计）')
    for name in ('本次素材', '账号旧作', '授权素材'):
        folder = workspace / name
        count = sum(1 for _ in media_files(folder))
        print(f'{name}（{count} 份）：{folder}')
    projects = workspace / '项目'
    print(f'项目（选片、剪辑单和成片，不作素材）：{projects}')
    print('可直接告诉 Agent 原片路径，不用搬文件。只有旧作或目录为空也能开始。')
    print('账号旧作放本人作品，获授权的镜头才可复用；纯参考片请另给路径，只学讲法，不剪入成片。')
    print('查旧作不需要登录：studio.cmd find "厨房 量房"。要把工具和账号旧作一起转交，双击「打包旧作.cmd」。')
    print('\n第一次用：把完整 ZIP 交给本机 Agent，说“帮我安装这个 ZIP”。')
    print('已安装：直接发来实拍，说“按小情以前的风格，帮我剪一条”。')
    print('新片配音只用纯曼波直读。首次合成前请在本工具目录运行「启用纯曼波.cmd」。')


def main():
    args = sys.argv[1:]
    if not args:
        if (ROOT / 'plan.json').is_file():
            args = ['render', str(ROOT / 'plan.json')]
        elif (ROOT / '素材').is_dir():
            args = ['scan', str(ROOT / '素材'), str(ROOT)]
        else:
            args = ['start']
    if len(args) == 1 and args[0] not in ('start', 'find', 'pack', 'import') and Path(args[0]).exists():
        path = Path(args[0])
        if path.is_dir() and (path / 'plan.json').is_file():
            path = path / 'plan.json'
        args = ['render' if path.suffix.lower() == '.json' else 'scan', str(path)]
    parser = argparse.ArgumentParser(description='装修广告后台剪辑｜时长和源入点均为毫秒')
    sub = parser.add_subparsers(dest='action', required=True)
    sub.add_parser('start', help='准备小情工作区，显示素材数量和给本地 Agent 的指令')
    sub.add_parser('find', help='按主题或作品号离线选片，不解码视频').add_argument('terms', nargs='*')
    sub.add_parser('import', help='批量导入旧作并去重').add_argument('sources', type=Path, nargs='+')
    sub.add_parser('pack', help='将工具和账号旧作打成一份自用 ZIP，可先导入').add_argument('sources', type=Path, nargs='*')
    listen = sub.add_parser('listen', help='离线转写一段普通话，返回原声文本和粗略字时码')
    listen.add_argument('source', type=Path)
    listen.add_argument('--span', type=int, nargs=2, metavar=('起始毫秒', '结束毫秒'),
                        help='只听写这一段，字时码仍从音轨开头算')
    grab = sub.add_parser('scan', help='为原片目录或单文件生成选片图')
    grab.add_argument('source', type=Path)
    grab.add_argument('destination', type=Path, nargs='?')
    when = grab.add_mutually_exclusive_group()
    when.add_argument('--at', type=int, nargs='+', help='单条原片的采样点，整数毫秒')
    when.add_argument('--step', type=int, help='固定间隔采样，整数毫秒')
    for action, help_text in (('voice', '整段试音、跟声校字幕和画面试排'), ('render', '配音、混音、剪辑、解码验片'),
                              ('handoff', '输出带总混、无字幕和贴纸的底片及独立 SRT，供二次剪辑')):
        sub.add_parser(action, help=help_text).add_argument('plan', type=Path)
    opts = parser.parse_args(args)
    folder = ROOT / '小情工作区' / '账号旧作'
    try:
        if opts.action == 'start':
            _start()
            return
        if opts.action == 'find':
            from catalog import find
            find(folder, ' '.join(opts.terms))
            return
    except (ValueError, OSError) as exc:
        parser.error(str(exc))

    # The common offline selection path needs only the standard library.
    import av
    start = perf_counter()
    try:
        if opts.action in ('import', 'pack'):
            if opts.sources:
                from intake import import_videos
                import_videos(opts.sources, folder)
            if opts.action == 'pack':
                from bundle import pack
                pack(folder)
            return
        if opts.action == 'listen':
            from listen import transcribe
            print(json.dumps(transcribe(opts.source.resolve(strict=True), opts.span), ensure_ascii=False))
            return
        if opts.action == 'scan':
            from scan import scan
            source = opts.source.resolve(strict=True)
            target = opts.destination.resolve() if opts.destination else source.parent
            with _output(target, '选片') as stage:
                scan(source, stage, opts.at, opts.step)
        else:
            _run(opts.action, opts.plan.resolve(strict=True))
    except (ValueError, OSError, RuntimeError, av.FFmpegError) as exc:
        parser.error(str(exc))
    print(f'本次 {opts.action} 耗时 {perf_counter() - start:.2f} 秒')


if __name__ == '__main__':
    main()
