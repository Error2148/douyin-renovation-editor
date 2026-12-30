"""Local edit runner. The host AI supplies the editorial decisions in plan.json."""

import argparse
from contextlib import contextmanager
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import perf_counter

from media import FPS, ROOT, STILLS, VIDEO, media_files, prepare_workspace, shots
from prepare import anchor_frames, caption_guide, prepare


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
    allowed = {'说明', 'shots', 'speeds', 'cues', 'layout', 'titles', 'stickers', 'narration', 'music',
               'sounds', 'mix', 'story', 'actions', 'anchor', 'masks', 'screens', 'photo_moves'}
    if plan.keys() - allowed:
        raise ValueError('无法识别的剪辑字段：' + ', '.join(plan.keys() - allowed))
    if 'mix' in plan and {'sounds', 'narration', 'music'} & plan.keys():
        raise ValueError('mix 是已合成的完整声音，请移除 sounds、music 和 narration')
    cuts = shots(plan, path.parent)
    if any(c.path and c.path.is_relative_to(ROOT / '小情工作区' / '账号旧作') for c in cuts):
        raise ValueError('不要直接剪入带旧声旧字的发布版。用 bank 找无字实拍，或用 borrow 取出干净段。')
    from wish import review_pickups
    review_pickups(cuts, path.parent, story='story' in plan)
    return plan, source, cuts


def _screening(plan, base, cuts):
    """Select from the retimed master, not from intended shot descriptions."""
    points = {}

    def sample(start, end, label):
        first = round(start * FPS / 1000)
        stop = round(end * FPS / 1000)
        # A very short shot may have only one or two distinct frames.
        for index in (first, (first + stop) // 2, stop - 1):
            points[index] = f'{label}  帧{index}'

    story = plan.get('story')
    if story:
        cues = plan['cues']
        # Skip the time card: the last line over actual old footage is the one
        # which can prematurely describe something still off screen.
        last = story.get('bridge', len(cues) + 1) - 2
        sample(*cues[last][:2], '揭晓前')
        first = story['reveal_shot'] - 1
        sample(plan['shots'][first - 1][0], plan['shots'][first][0], '成屋')
    else:
        brief = base / '愿望.json'
        if not brief.is_file():
            return points
        files = json.loads(brief.read_text(encoding='utf-8-sig'))['本次素材']
        if not files:
            return points
        submitted = {Path(name) for name in files}
        chosen = [i for i, cut in enumerate(cuts) if cut.path in submitted]
        if not chosen:
            print('选镜复查｜本次给的实拍一镜也没用。核对愿望和选片，不能让旧作代替她要展示的事。')
        elif len(chosen) != len(cuts):
            # Source identity comes from the resolved paths; cut times come from
            # this edition after narration, which can move the original cuts.
            for i in chosen:
                start = plan['shots'][i - 1][0] if i else 0
                sample(start, plan['shots'][i][0], f'本次镜{i + 1}')
    return points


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
    first = None
    for i, (_, source, *_) in enumerate(plan['shots'], 1):
        if Path(source).suffix.lower() in STILLS:
            if first is None:
                first = i
            if i < len(cuts) - 1:
                continue
            last = i
        elif first is not None:
            last = i - 1
        else:
            continue
        longest = max(range(first, last + 1), key=lambda k: cuts[k] - cuts[k - 1])
        print(f'照片连段｜镜{first}–{last} 共 {cuts[last] - cuts[first - 1]} ms，'
              f'最长一张是镜{longest}，{cuts[longest] - cuts[longest - 1]} ms。'
              '一图只讲一个看点。连着翻照片时先缩稿、穿插真动作；轻推拉不能替代新信息。')
        first = None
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
    reply = ''.join(lines[first:stop])
    begin, end = plan['cues'][first][0], plan['cues'][stop - 1][1]
    # A sentence may join two places even when each screen aligns with its own cut.
    start = 0
    scenes = []
    for index, (cut, _, _, note) in enumerate(plan['shots'], 1):
        if start >= end:
            break
        if cut > begin:
            scenes.append(f'镜{index} {max(start, begin)}–{min(cut, end)} ms {note}')
        start = cut
    del lines[first:stop]
    _save_json(folder / '盲读.json', {'正片': full, '少一句': ''.join(lines)})
    brief = folder.parent / '愿望.json'
    if brief.is_file():
        wish = json.loads(brief.read_text(encoding='utf-8-sig'))['愿望']
        print(f'小情原话｜{wish}\n亮相前的回应｜{reply}')
        print('接的还是这一家人的心愿吗？若突然换成一道家具选择题，回到住户原话。'
              '若只是换个说法重复心愿，说出眼前哪个细节让你惦记他们改完的家。')
    if len(scenes) > 1:
        print('同一句跨镜｜' + ' → '.join(scenes))
        print('这句话会让人以为是同一个地方、同一次操作吗？跨房间不要连成一个位置关系或因果。'
              '先看接点两边的固定细节；认不出是原处就分开讲。')
    mode = '只读原声和配音，略去仅字' if spoken else '纯文字故事，按屏读'
    print(f'盲读｜{mode}。对照稿去掉第 {first + 1}–{stop} 屏。只给陌生读者「正片」。'
          '先记最想看什么，别提示成屋画面。再和愿望原话比，哪些新添的事实找不到出处？'
          '再读「少一句」。若只少了一句套话或猜出来的方案，改成有实拍依据的带看。')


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
        print('接话对读｜旧处为什么难住这家人？能认出小情，看到她在做什么吗？'
              '没有设计过程时，可用一次查看、一句带着住户心愿的提问接到成屋。')
    elif len(plan['shots']) > 1:
        print('逐镜对读｜关字能认出动作吗？单问答完别换题，服务片别用无关的量房或记录顶替答案。'
              '带看留时间，互动留话口。')
        print('收尾对读｜只听最后一句，会等着看什么？再关声看最后一镜，手实际碰到什么、做到哪一步？'
              '说要示范、让人看或请人判断，最后却没拍到，就删掉那一步或换题；问句也一样。')
    if not story:
        if 'anchor' in plan:
            first, last, shot = plan['anchor']
            text = ''.join(row[3] for row in cues[first - 1:last])
            print(f'开头与答句｜「{cues[0][3]}」→ 镜{shot}「{text}」。'
                  '时序通过不等于内容成立。封面、开头、答句和落脚处，是否还在讲同一件事？')
        elif len(plan['shots']) > 1:
            print('讲具体摆法、操作或两件东西的关系时，用 anchor 标出完整答句和能独立证明它的主镜。'
                  '几处并列经历、业务范围和闲聊不强凑同一镜。')
        print('去掉配文再看：听得出小情在帮哪种街坊、替人省什么事吗？只剩动作报菜名，不算同城片。'
              '单问已答清、日常聊天、仅字反差按本题收尾。')
    if len(plan['shots']) > 1:
        start = cursor = 0
        empty = '无对应台词或字幕'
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
                if kind != '仅字' and a < start:
                    print(f'跨镜口播｜「{text}」在镜{index}入画前 {start - a} ms 已起句。'
                          '若在指人或地点，核对说到那个词时是否还在别处。')
                role = '·回应' if story and j + 1 == story['reply'] else ''
                text = f'第{j + 1}屏{kind}{role} {text}'
                lines.append(f'{max(start, a)}–{min(end, b)} {text}')
            if story:
                if index == story['problem_shot']:
                    note = '旧况：' + note
                elif index == story['visit_shot']:
                    note = '接手：' + note
                    caption = cues[cursor][3] if cursor < len(cues) and cues[cursor][0] <= start else '无当屏字幕'
                    print(f'人物入画 {start} ms｜「{caption}」——只看到这里，会把现场的人认成业主吗？'
                          '看接点两侧的脸、字幕和称呼，先分清角色再往下剪。')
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
            print('回应的几行同时出现。若后半句换了意思，拆开随话出字，别提前揭底。')
        print('把成屋遮住，回查这句：住户说过吗？现场拍到了吗？只在成屋看到摆法，'
              '不能倒推谁决定过什么、少做了什么、为什么这样设计。')
        bridge = plan['story'].get('bridge')
        needs = plan['story'].get('needs')
        if needs:
            reply = ''.join(row[3] for row in cues[needs[1]:bridge - 1 if bridge else None])
            print('列完要求到过门或亮相｜' + (reply or '直接过门，回看前面的回应能否接住这些要求。'))
        if bridge:
            first, last = plan['cues'][bridge - 1][0], plan['cues'][-1][0]
            print(f"过门 {proof['reveal_ms'] - first} ms，整卡读全 {proof['reveal_ms'] - last} ms，"
                  f"成品 {proof['result_ms']} ms。过门抢戏就减句或直切。")
        print(f"从 {proof['reveal_ms']} ms 起留 {proof['result_ms']} ms 看成品。"
              '关声看一遍：停得最久的是这家人最盼的变化，还是陪衬？')
        start = proof['reveal_ms']
        for index, (end, _, _, note) in enumerate(plan['shots'][story['reveal_shot'] - 1:], story['reveal_shot']):
            print(f'  成屋镜{index}｜{end - start} ms｜{note}')
            start = end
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


def _dry_audio(path, data):
    import numpy as np
    from output import pcm

    peak = float(np.max(np.abs(data)))
    pcm(path, (data / max(peak / 0.85, 0.01))[None, :])


def _audition(base, voices, plan, timing):
    if not voices:
        print('无独立配音；原声或完整总混随成片检查。')
        return
    over = any(row['gap_ms'] < 0 for row in timing)
    with _output(base, '试音') as folder:
        for index, take in voices.items():
            name = f'{index:02}' if index == take.last else f'{index:02}-{take.last:02}'
            _dry_audio(folder / f'{name}.wav', take.samples)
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
    plan, source, cuts = _load(path)
    base = path.parent
    voices = narrate(plan, base, base / '.配音缓存', measure=action == 'voice')
    if voices and 'anchor' in plan:
        anchor_frames(plan)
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
            if not voices:  # No 试音 directory to carry the timeline for a text or location-audio cut.
                _save_timeline(folder, plan)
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
        screening = {} if handoff else _screening(plan, base, cuts)
        result = inspect(movie, plan, screening)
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
        if not handoff:
            if screening and 'story' in plan:
                print('话画对照/001.jpg｜左边最后一句说出口时，画面已经是右边的成屋了吗？'
                      '收声前还在旧屋，只能邀人看、留悬念，不能指着将来的画面说眼下已经看见。')
            elif screening:
                print('话画对照｜把补镜全拿掉，只看这个目录里本次入选的实拍。'
                      '先凭周围的物件认房间、用途和施工阶段，再听整段口播、读配文。'
                      '不靠别家的画面，还能说这是给谁用、做什么的吗？不符就换讲法。')
            print('交付前冷审｜现在单独用客户端的 read 直接读本版「回听.wav」，听返回的音频附件。'
                  '不要经 eval 转发或用转写代替。没有听到音频就不定版。')
            print('有独立任务工具就另请一个新观众，只给原话、MP4、回听.wav、编号图、封面和配文。'
                  '没有工具就先只看封面和开头记下预期，再关声看画。能指出完整回答的那个镜头吗？'
                  '没认出小情在做什么、几家像一家、后半换题，回到原片重剪。'
                  '通过后用 finish 加本版成片目录交片，让下次选镜避开重复。')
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
    print('用 wish 接收原话和素材，borrow 取本机旧作片段，bank 查随包补镜。time 默认纯曼波女声；指定男声加 --voice ryan，住户揭晓另加 --story。')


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
    if args[0] == 'cover':
        from cover import main as cover
        return cover(args[1:])
    parser = argparse.ArgumentParser(description='装修广告后台剪辑｜时长和源入点均为毫秒')
    sub = parser.add_subparsers(dest='action', required=True)
    sub.add_parser('start', help='准备小情工作区，显示素材数量和给本地 Agent 的指令')
    wish = sub.add_parser('wish', help='用一句话和实拍新建本机剪辑项目')
    wish.add_argument('brief', help='小情的愿望原话')
    wish.add_argument('sources', nargs='*', type=Path, help='本批素材的路径，可混合文件和目录')
    wish.add_argument('--archive', action='store_true', help='只用历史素材，不读本次素材目录')
    sub.add_parser('bank', help='查看可复用的历史无字实拍').add_argument('terms', nargs='*')
    excerpt = sub.add_parser('borrow', help='从本机账号旧作按源帧取原速无声画面，逐帧核对旧字')
    excerpt.add_argument('source', type=Path, help='find 返回的本机旧作路径')
    excerpt.add_argument('first', type=int, help='从零计的首帧号')
    excerpt.add_argument('stop', type=int, help='最后保留的一帧之后的帧号')
    excerpt.add_argument('project', type=Path, help='本次 wish 项目目录')
    excerpt.add_argument('--crop', type=int, nargs=4, metavar=('左', '上', '宽', '高'), help='原画像素，默认保留全幅')
    sub.add_parser('finish', help='冷审通过后核对交付三件套，记住本版补镜').add_argument('folder', type=Path)
    script = sub.add_parser('time', help='先实测口播，输出可直接用于剪辑单的字幕时间')
    script.add_argument('script', type=Path, help='UTF-8 口播稿，每行一屏，保留朗读标点')
    script.add_argument('--voice', choices=('mambo-pure', 'ryan', 'melo'),
                        help='默认纯曼波女声；指定男声用 ryan，复剪旧版可用 melo')
    script.add_argument('--story', action='store_true', help='住户揭晓片按 story 的分句和节奏试读')
    script.add_argument('--speed', type=float)
    sub.add_parser('cover', help='从干净实拍生成独立封面，详见 cover --help')
    sub.add_parser('find', help='按主题或作品号离线选片，不解码视频').add_argument('terms', nargs='*')
    sub.add_parser('import', help='批量导入旧作并去重').add_argument('sources', type=Path, nargs='+')
    sub.add_parser('pack', help='将工具和账号旧作打成一份自用 ZIP，可先导入').add_argument('sources', type=Path, nargs='*')
    listen = sub.add_parser('listen', help='离线转写一段普通话，返回原声文本和粗略字时码')
    listen.add_argument('source', type=Path)
    listen.add_argument('--wav', type=Path, help='另存实际解码声音供回听，文件须不存在')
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
        if opts.action == 'bank':
            from wish import bank
            bank(opts.terms)
            return
        if opts.action == 'finish':
            from wish import finish
            finish(opts.folder)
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
        if opts.action == 'wish':
            from wish import start as begin
            begin(opts.brief, opts.sources, opts.archive, _output)
            return
        if opts.action == 'borrow':
            from borrow import extract
            from catalog import archive_key
            if any(str(p).startswith(('//', '\\\\')) for p in (opts.source, opts.project)):
                raise ValueError('旧作和项目须在本机')
            source = opts.source.resolve(strict=True)
            project = opts.project.resolve(strict=True)
            if not source.is_relative_to(folder) or source.suffix.lower() not in VIDEO or not source.is_file():
                raise ValueError('请用 find 返回的「账号旧作」本机视频路径')
            if project.parent != folder.parent / '项目' or not (project / '愿望.json').is_file():
                raise ValueError('请指定本次 wish 项目目录')
            with _output(project, '旧作取段') as stage:
                info = extract(source, stage, opts.first, opts.stop, opts.crop)
                info['key'] = archive_key(source)
                _save_json(stage / '来源.json', info)
                print(f"旧作原速无声｜源帧 [{opts.first},{opts.stop})，{info['duration_ms']} ms。"
                      '取段.mp4 的入点从 0 算。逐页检查每一格，旧字幕、旧转场、隐私或动作被裁掉就换段。')
            return
        if opts.action == 'time':
            from voice import time_script
            script = opts.script.resolve(strict=True)
            draft, take = time_script(script, opts.speed, voice=opts.voice, story=opts.story)
            with _output(script.parent, '读稿') as stage:
                _save_json(stage / '口播.json', draft)
                _save_json(stage / '字音.json', take.tokens)
                _dry_audio(stage / '干声.wav', take.samples)
                for index, (a, b, _, text) in enumerate(draft['cues'], 1):
                    print(f'{index:02}  {a:>5}–{b:>5}  {text}')
                print(f'实读 {take.duration_ms} ms。单独用客户端的 read 直接听「干声.wav」音频附件，'
                      '核对多音字和句尾，再用口播.json 的两项排镜。')
            return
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
            print(json.dumps(transcribe(opts.source.resolve(strict=True), opts.span, wav=opts.wav), ensure_ascii=False))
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
