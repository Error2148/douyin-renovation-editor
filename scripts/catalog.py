"""Shortlist references by published topic or local filename, without opening media."""

import json
import re

from media import ROOT, VIDEO, media_files, video_id, work_id


# Points are inside the relevant shots of the reviewed exports, not cut positions for a new film.
_GUIDES = {
    '7710575491464214985': ('人物带路', '从住户的问题进门，跟小情拉尺看墙，接回她手上的活。',
                            '300 3600 5900 7300 8500 21100 22800'),
    '7706870745544784563': ('业主故事', '讲清真实顾虑，用包家具、铺膜等动作回答，最后回到人。',
                            '2200 4900 6900 8100 19700 21000 25900'),
    '7712792854116325706': ('单问快答', '只问一件事，用旧柜、新柜和开门试用作答，留一镜看完。',
                            '500 3800 5100 8800 13000'),
    '7662332122489423282': ('旁白揭晓', '先讲住户和旧屋，揭晓前收声，把最后一段留给完工全景。',
                            '500 6400 15200 20000 26500'),
    '7717633190449647242': ('字幕反差', '楼外带进屋内，施工动作串起变化，最后看全景，不必全程配音。',
                            '500 4500 8100 11000 14500 22800 25500 29000'),
}


def _score(terms, tags, stem):
    # Prefer complete matches, but accept natural phrases like “厨房量房”.
    label = f'{tags} {stem}'.casefold()
    return sum(2 if term in label else 1 if any(tag in term for tag in tags.split()) else 0
               for term in terms)


def find(folder, query):
    works = json.loads((ROOT / 'assets' / 'works.json').read_text(encoding='utf-8-sig'))
    wanted = work_id(query)
    terms = set(re.findall(r'\w+', query.casefold())) if not wanted else set()
    local = []
    known = set()
    total = 0
    for path in sorted(media_files(folder, VIDEO)):
        total += 1
        number = video_id(path)
        if number:
            if number in known:
                continue
            known.add(number)
        if wanted and wanted != number:
            continue
        score = _score(terms, works.get(number, ''), path.stem)
        if score or not terms:
            local.append((score, number, path))
    local.sort(key=lambda row: (row[0], row[1] in _GUIDES), reverse=True)
    print(f'离线选片｜本机旧作 {total} 条，账号目录 {len(works)} 条。只查文件名和主题，未读视频。')
    if local:
        for score, number, path in local[:3]:
            if score < local[0][0]:
                break
            print(f'本机 · {works.get(number, "文件名匹配，内容待核实")}\n  {path}')
            if number in _GUIDES:
                print(f'  需看样片才 scan 此文件，原版关键帧 --at {_GUIDES[number][2]}')
    else:
        print('本机没有匹配旧作；只学剪法不必取片。')

    # With a good local match do not distract an agent with download links.
    remote = []
    if wanted or terms:
        if not local or local[0][0] < 2 * len(terms):
            for number, tags in works.items():
                if number in known or (wanted and wanted != number):
                    continue
                score = _score(terms, tags, '')
                if wanted or score > (local[0][0] if local else 0):
                    remote.append((score, number))
            remote.sort(key=lambda row: (row[0], row[1] in _GUIDES), reverse=True)
    for score, number in remote[:2]:
        if score < remote[0][0]:
            break
        print(f'仅目录 · {works[number]}（缺画面才核对，不是文件）\n  https://www.douyin.com/video/{number}')

    best = local[0][1] if local else remote[0][1] if remote else None
    if best not in _GUIDES and not wanted:
        scores = {number: _score(terms, works[number], '') for number in _GUIDES}
        best = max(scores, key=scores.get)
        if terms and not scores[best]:
            best = None
    if best in _GUIDES:
        mode, advice, _ = _GUIDES[best]
        print(f'可借鉴 · {mode}（{best}）：{advice}')
    elif not local and not remote:
        print('目录也未命中。按本次实拍选题，不拿不相关的案例替代。')
    else:
        print('先核对画面：有人做事就跟人，只有一处细节就围绕它单问快答。')
    print('旧作默认只参考。能否复剪、是否同一户，另行核实。')
