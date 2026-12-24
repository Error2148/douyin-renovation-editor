"""Local edit runner. The host AI supplies the editorial decisions in plan.json."""

import argparse
from contextlib import contextmanager
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import perf_counter

from media import ROOT, media_files, shots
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
        print(f'字幕 {i}–{take.last}  {take.duration_ms} ms  收短 {len(take.pauses)} 处共 {saved} ms  '
              f'距下一段/片尾 {room:+d} ms  {label}')
        lines.append({'cue': i, 'last_cue': take.last, 'duration_ms': take.duration_ms,
                      'gap_ms': room, 'end_minus_caption_ms': start + take.duration_ms - end,
                      'pauses': take.pauses})
    return lines


def _load(path):
    plan = json.loads(path.read_text(encoding='utf-8-sig'))
    prepare(plan)
    caption_guide(plan, None)
    ms = plan['shots'][-1][0]
    if not 20000 <= ms <= 30000:
        raise ValueError(f'推广片目标 20–30 秒，当前 {ms} ms。请重排信息；缺镜头先补素材，不填充黑帧。')
    allowed = {'说明', 'shots', 'speeds', 'cues', 'layout', 'titles', 'stickers', 'narration', 'music', 'sounds', 'mix'}
    if plan.keys() - allowed:
        raise ValueError('无法识别的剪辑字段：' + ', '.join(plan.keys() - allowed))
    if 'mix' in plan and {'sounds', 'narration', 'music'} & plan.keys():
        raise ValueError('mix 是已合成的完整声音，请移除 sounds、music 和 narration')
    shots(plan, path.parent)
    return plan


def _save_timeline(folder, plan):
    _, srt = prepare(plan)
    _save_json(folder / '剪辑单.json', plan)
    (folder / '字幕.srt').write_text(srt, encoding='utf-8-sig', newline='\r\n')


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
    from output import encode, inspect, pcm
    from sound import mixdown
    from voice import narrate

    start = perf_counter()
    plan = _load(path)
    base = path.parent
    voices = narrate(plan, base, base / '.配音缓存', measure=action == 'voice')
    timing = _timing(plan, voices)
    if action == 'voice':
        _audition(base, voices, plan, timing)
        return
    track = mixdown(plan, base, voices)
    mixed = perf_counter()
    handoff = action == 'handoff'
    with _output(base, '剪映交接' if handoff else '成片') as stage:
        movie = stage / ('无字底片.mp4' if handoff else '推广片.mp4')
        image_plan = dict(plan, cues=[], layout=[], titles=[], stickers=[]) if handoff else plan
        encode(movie, image_plan, base, track)
        encoded = perf_counter()
        result = inspect(movie, plan)
        result.update(speech=timing, shots=len(plan['shots']), captions=len(plan['cues']),
                      seconds={'audio': round(mixed - start, 2), 'video': round(encoded - mixed, 2),
                               'inspect': round(perf_counter() - encoded, 2)})
        _save_json(stage / '验片.json', result)
        _save_timeline(stage, plan)
        pcm(stage / '总混.wav', track)
        print(f"已解码核对 {result['frames']} 帧，{result['duration_ms'] / 1000:g} 秒，"
              f"峰值 {result['peak_dbfs']} dBFS。请看审片图并复听。")
        print('机器回听（可能有同音误识）：' + (result['readback'] or '未辨出普通话'))
        for warning in result['warnings']:
            print('需检查：' + warning)


def _start():
    workspace = ROOT / '小情工作区'
    print('星钻修缮小情｜本机照片和视频（按文件格式统计）')
    for name in ('本次素材', '账号旧作', '授权素材'):
        folder = workspace / name
        folder.mkdir(parents=True, exist_ok=True)
        count = sum(1 for _ in media_files(folder))
        print(f'{name}（{count} 份）：{folder}')
    projects = workspace / '项目'
    projects.mkdir(exist_ok=True)
    print(f'项目（选片、剪辑单和成片，不作素材）：{projects}')
    print('可直接告诉 Agent 原片路径，不用搬文件。只有旧作或目录为空也能开始。')
    print('账号旧作放本人作品，获授权的镜头才可复用；纯参考片请另给路径，只学讲法，不剪入成片。')
    print('查旧作不需要登录：studio.cmd find "厨房 量房"。要把工具和账号旧作一起转交，双击「打包旧作.cmd」。')
    print('\n复制下一行给能读图、运行本机命令的 Agent：')
    print(f'请先读「{ROOT / "SKILL.md"}」，为「星钻修缮小情」从工作区或我给的路径找素材，'
          '参考账号旧作，自选题目，在本机剪一条 20–30 秒同城推广片并另做竖版封面。'
          '先用 studio.cmd find 在本地选参考，不逐条打开抖音。不要上传素材或发布。')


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
    sub.add_parser('listen', help='离线转写一段普通话，返回原声文本和粗略字时码').add_argument('source', type=Path)
    grab = sub.add_parser('scan', help='为原片目录或单文件生成选片图')
    grab.add_argument('source', type=Path)
    grab.add_argument('destination', type=Path, nargs='?')
    when = grab.add_mutually_exclusive_group()
    when.add_argument('--at', type=int, nargs='+', help='单条原片的采样点，整数毫秒')
    when.add_argument('--step', type=int, help='固定间隔采样，整数毫秒')
    for action, help_text in (('voice', '整段试音、收短停顿、跟声校字幕'), ('render', '配音、混音、剪辑、解码验片'),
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
            print(json.dumps(transcribe(opts.source.resolve(strict=True)), ensure_ascii=False))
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
