"""Start a local cut from the user's own words; story decisions belong to the host editor."""

import json
from pathlib import Path

from media import ROOT, STILLS, VIDEO, media_files, prepare_workspace, shots

_WORKSPACE = ROOT / '小情工作区'
_PICKUPS = ROOT / 'assets' / 'pickups'
_USAGE = _WORKSPACE / '选镜记录'


def _incoming(sources):
    for path in sources:
        if str(path).startswith(('//', '\\\\')):
            raise ValueError('只接收本机文件或文件夹')
        path = path.resolve(strict=True)
        if path.is_dir():
            yield from sorted(media_files(path))
        elif path.is_file() and path.suffix.lower() in STILLS | VIDEO:
            yield path
        else:
            raise ValueError(f'不是支持的照片或视频：{path}。文字要求直接写在愿望里。')


def start(wish, sources, archive, output):
    from datetime import datetime
    from scan import scan_files

    if not wish.strip():
        raise ValueError('请把小情的原话传给 wish')
    if sources and archive:
        raise ValueError('--archive 只从旧作取材，不同时接收新片路径')
    prepare_workspace(_WORKSPACE)
    files = [] if archive else list(dict.fromkeys(_incoming(sources or [_WORKSPACE / '本次素材'])))
    if sources and not files:
        raise ValueError('本次给的路径中没有支持的照片或视频；未拿旧项目代替')
    name = datetime.now().strftime('%Y%m%d-%H%M%S')
    with output(_WORKSPACE / '项目', name) as stage:
        brief = {'愿望': wish, '本次素材': [str(path) for path in files]}
        (stage / '愿望.json').write_text(json.dumps(brief, ensure_ascii=False, indent=2), encoding='utf-8')
        if files:
            folder = stage / '选片'
            folder.mkdir()
            items = scan_files(files, folder)
            duration = sum(item['duration_ms'] or 0 for item in items)
            print(f'本次实拍视频共 {duration/1000:.2f} 秒（未剔除不可用部分）。看选片/*.jpg 和素材索引.json。')
            print('先别翻旧作。每个关键动作发生在哪儿，旁边有什么能认出用途？'
                  '从本次实拍想一个街坊能遇上的麻烦，再找能帮它说清楚的镜头。')
        else:
            print('没有使用新片，也没有选片目录。先查本机获准复用的旧作和实拍。'
                  '只有主题目录时，请提供自己的视频或照片，不能把目录当成原片。')
    print('先看现场，找一件观众在意的事。find 查相似旧作，bank 查随包补镜；写口播后先 time 实测再排镜。')
    print('本条没指定声音就用纯曼波女声；明确要男声时给 time 加 --voice ryan。住户揭晓另加 --story。')


def finish(folder):
    """Remember only the approved cut, never an audition, draft or rejected export."""
    from tempfile import TemporaryDirectory

    folder = folder.resolve(strict=True)
    project = folder.parent
    if project.parent != _WORKSPACE / '项目' or not (project / '愿望.json').is_file():
        raise ValueError('请指定 wish 项目内通过冷审的成片目录')
    movie, cover, copy = (folder / name for name in ('推广片.mp4', '封面.jpg', '发布配文.txt'))
    for file in (movie, cover, copy):
        if not file.is_file() or not file.stat().st_size:
            raise ValueError(f'定版还缺：{file.name}')
    text = copy.read_text(encoding='utf-8-sig').strip()
    if not text:
        raise ValueError('发布配文不能为空')
    plan = json.loads((folder / '剪辑单.json').read_text(encoding='utf-8-sig'))
    checks = json.loads((folder / '验片.json').read_text(encoding='utf-8-sig'))
    used = {key for _, key, _ in _borrowed(shots(plan, project))}
    # One atomic entry per project. A revision replaces its own selection, even if now empty.
    if _USAGE.resolve() != _USAGE:
        raise ValueError('选镜记录目录不能是链接')
    _USAGE.mkdir(exist_ok=True)
    with TemporaryDirectory(dir=_USAGE) as stage:
        pending = Path(stage) / 'ids.txt'
        pending.write_text('\n'.join(sorted(used)), encoding='utf-8')
        pending.replace(_USAGE / (project.name + '.txt'))
    direct = sum(':' in key for key in used)
    extra = f'、{direct} 个旧作取段' if direct else ''
    print(f"定版 {checks['duration_ms'] / 1000:g} 秒｜本机记录 {len(used) - direct} 个补镜编号{extra}，未发布。")
    print(f'成片：{movie}\n封面：{cover}\n配文：{copy}\n{text}')


def _borrowed(cuts):
    for n, cut in enumerate(cuts, 1):
        path = cut.path
        if not path:
            continue
        if path.parent == _PICKUPS:
            key = path.stem.upper()
        elif path.name == '取段.mp4' and path.parent.name.startswith('旧作取段'):
            info = json.loads((path.parent / '来源.json').read_text(encoding='utf-8-sig'))
            key = f"{info['key']}:{info['first']}:{info['stop']}"
        else:
            continue
        yield n, key, cut.end - cut.start


def _ranges(key, records):
    # Compare selected source blocks, not the shorter intervals eventually shown in the film.
    if ':' in key:
        source, first, stop = key.split(':')
        yield source, int(first), int(stop)
    elif key in records:
        row = records[key]
        for part in row.get('parts', (row,)):
            yield f"#{part['source']:03}", part['first'], part['stop']


def _last_use(records, current=(), exclude=None):
    # No customer files, scripts or project folders are searched.
    last = {}
    history = sorted((p for p in _USAGE.glob('*.txt') if p.stem != exclude),
                     key=lambda p: p.stat().st_mtime_ns, reverse=True)
    for age, path in enumerate(history, 1):
        for code in path.read_text(encoding='utf-8').splitlines():
            last.setdefault(code, age)
    if last and (any(':' in key for key in last) or any(':' in key for key in current)):
        spans = {}
        for key, age in last.items():
            for source, first, stop in _ranges(key, records):
                spans.setdefault(source, []).append((first, stop, age))
        for key in current or records:
            for source, first, stop in _ranges(key, records):
                for a, b, age in spans.get(source, ()):
                    if first < b and a < stop:
                        last[key] = min(age, last.get(key, age))
    return last


def _inventory():
    # Public installations can borrow from local originals without a private clip library.
    if not _PICKUPS.exists():
        return []
    return json.loads((_PICKUPS / 'index.json').read_text(encoding='utf-8-sig'))


def review_pickups(cuts, project, *, story=False):
    """Compare the cut with source observations and other local selections."""
    borrowed = list(_borrowed(cuts))
    if not borrowed:
        return
    if story:
        raise ValueError('多户补镜或另取的旧作不能插进本户前后揭晓。只使用能确认同户的实拍。')
    records = {row['id']: row for row in _inventory()}
    print('补镜原片对读｜下列是看原片时的记录，不是本次分镜。核对字幕和口播，别让建议听成做过的案例。')
    for n, code, _ in borrowed:
        if ':' in code:
            print(f'镜{n} 旧作取段 {code}｜看来源.json 和每帧图，不替旧案补经历，检查字边和动作。')
        else:
            row = records[code]
            print(f"镜{n} {code} · #{row['source']:03}｜{row['label']} {row.get('limits', '')}".rstrip())
    keys = {code for _, code, _ in borrowed}
    if len({source for key in keys for source, _, _ in _ranges(key, records)}) > 1:
        print('来自多条旧作。在正片第一次换现场时就交代是几处举例，不能只写在说明或发布配文。'
              '一句说同一处的位置、过程或结果，不能说一半就换成另一家。')
    last = _last_use(records, keys, project.name if project.parent == _WORKSPACE / '项目' else None)
    seen = [(n, code, ms) for n, code, ms in borrowed if code in last]
    if not seen:
        return
    details = '、'.join(f'镜{n} {code}（前{last[code]}条）' for n, code, _ in seen)
    print(f'选镜复查｜本片 {cuts[-1].end} ms，其中 {sum(ms for _, _, ms in seen)} ms '
          f'来自其他定版用过的补镜或有交集的旧作取段：{details}。不是逐帧重合时长。')
    if any(n in (1, len(cuts)) for n, _, _ in seen):
        print('开头或结尾又用了旧镜。删掉套用的亮相、记录或邀约，让本次独有的动作开场或收尾。')
    print('没点题就从未用过的动作重新选题。指定内容确需这段证据才保留，不用无关画面顶替。')


def bank(terms):
    from catalog import _terms

    records = _inventory()
    if not records:
        print('本机没有补镜。请解压 Windows 完整包，双击「只导入素材.cmd」。也可用 import 导入本人旧作、borrow 取段。')
        return
    labels = {row['id']: f"{row['id']} {row['label']}".casefold() for row in records}
    wanted = _terms(' '.join(terms), labels.values())
    ranked = [(sum(t in labels[row['id']] for t in wanted), row) for row in records]
    print('历史实拍补镜｜无声、无业务字幕。先看图，择用前再 scan。片号只表出处，不代表同一住户。')
    last = _last_use({row['id']: row for row in records})
    # Browsing is for fresh ideas. An explicit search keeps all evidence available.
    browsing = not wanted and bool(last) and any(row['id'] not in last for row in records)
    if browsing:
        print('自由选题｜下列编号本机还没定版用过。选片图是整页；查全部匹配请加实物词或编号。')
    elif last:
        print('同等匹配先看未用或更久没用的。标记只指本机定版，不是抖音发布记录。')
    pages = {}
    for hits, row in sorted(ranked, key=lambda pair: (-pair[0], -last.get(pair[1]['id'], float('inf')))):
        code = row['id']
        if (wanted and not hits) or (browsing and code in last):
            continue
        recent = f'  【前{last[code]}条定版用过】' if code in last else ''
        print(f"@/pickups/{code}.mp4  {row['ms']}ms  #{row['source']:03}  {row['label']}{recent}")
        if wanted and row.get('limits'):
            print('  取材边界：' + row['limits'])
        pages[row['page']] = None
    if not pages:
        print('无命中。用单个实物词重查，或运行 bank 看选题候选。')
    for page in pages:
        print(f'选片图：{_PICKUPS / page}')
