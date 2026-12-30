"""Shortlist local references by story, household need, export prefix or work ID."""

import json
import re

from media import ROOT, VIDEO, media_files, video_id, work_id


# Points inside reviewed shots, not cut positions for a new film. Order breaks ties.
_GUIDES = {
    '7664559433293344457': ('先看灶墙黑在哪，再看小情伸手查同一处。浅色客厅能答温馨，不能证明除霉或收纳量。',
                            '1170 5570 9430 12170 16030 22070 27120'),
    '7723184452918055014': ('纸箱落到搬家顾虑，跟橙衣进门，留完整开合再回她的笑脸。听清“不一定”和“有些项目”。',
                            '2370 4830 6270 8870 12730 14500 15700 17330 19870 24800 28130'),
    '7679344058423076041': ('路远、只改一间，接不接？看旧灶怎样托住问题，听答复怎样先限定范围。来电不是成交。',
                            '2000 3370 7170 8870 11070 14370 15470 19870'),
    '7710575491464214985': ('进厨房、蹲下看、横尺量门洞，三镜交代谁在做事。混剪不作工期证明。',
                            '3370 6130 7230 8470 14370 21530'),
    '7673336381633471910': ('上学赶入住，地板和阳台一坏一好。看地面、谈要求后直接切绿沙发，没报天数；法式画面不证环保。',
                            '3370 6930 8300 16570 19330 21130 24270 25370'),
    '7665313928860019686': ('桌边写下极简和灯带，揭晓跟着顶角亮线走。买房款、预算和片中实花是三笔数。',
                            '1170 11630 17130 19870 21500'),
    '7663441159797075018': ('孙女为什么急着改？从黄地砖、旧灶接到量墙。需求后短插反应，亮新屋就撤；不是奶奶回家的实拍。',
                            '1170 6270 11070 16570 18770 20000 21470 24900 25300'),
    '7662332122489423282': ('从退休定居讲到绿墙裙、花砖，记录委托后看暖灯和木餐桌。没有施工经过，别补厨房验收。',
                            '1170 6670 10530 14930 18770 19630'),
    '7668262037681032777': ('小厨房、蹲坑、嫁妆柜各讲一件家事。反例在结尾：只见客餐厅，不能断言换了坐便或留了旧柜。',
                            '2270 8870 9970 13270 16030 19330 24270 28770'),
    '7671973633085968795': ('狭厨和霉斑之后，先听来人说，再看窗边量尺时逐行出要求。让木色回应中古风，不替霉墙作结。',
                            '1730 4470 9900 11630 15470 17670 20430 23730'),
    '7672342761928237385': ('从旧楼外观到屋内插座，最后慢看餐桌和软装。插座火光是特效，第一人称也不是买家录音。',
                            '1730 6130 11330 12170 14930 19470 24270'),
    '7672725299645225179': ('看旧墙脚、桌边谈，再看虚焦底上四项偏好怎样累积。百叶窗能答复古，没开柜就不说收纳已解决。',
                            '1730 6130 10530 13270 17130 21800 25930'),
    '7701658632303157171': ('跟人看墙、走巷，两轮新旧对照放在中段，再回小情上楼。不要把两组房间拼成一户。',
                            '2830 4470 6130 10770 11530 12400 14130 16030 30870'),
    '7717263801988995209': ('楼外到旧厨卫，要求后单插短反应再拆改。字卡后看客厅、卧室和洗手区，不把插片当客户。',
                            '100 2130 6300 11500 15270 17100 17700 25470 27300 28730 33570 38300'),
    '7717633190449647242': ('首闪不是揭晓。要求直切拆改，报时后才沿餐桌推进客厅。同题两版成品不同，不能互拼验收。',
                            '100 2210 7680 10660 12340 14180 19940 21720 23530 24940 29000'),
    '7721325465256643931': ('看蹲厕台阶、堆物和交流时的笑脸。末尾客餐厅仍在推广，没回答厨卫动线，笑脸不是验收证言。',
                            '170 3370 5170 6100 7600 9400 10800 13270 13830 16570'),
    '7676052136509356146': ('整套换看全景，只换门看双手。后面连烟机也变了，不能把整厨当作换门成果。',
                            '7230 8870 10530 11630 14370 16570'),
    '7702417312440414131': ('从包高柜到抬沙发，再到家具归位。用三个状态交代谁收拾，不用空客厅证明防霉。',
                            '8330 10530 12730 16570 17670 20970 23170 24270'),
    '7699434958582441715': ('看马桶旁的扶手和淋浴凳，分清适老设施与长辈群像。会场不能证明有补贴。',
                            '1530 7230 8330 11070 21530 23730'),
    '7703146517637501914': ('先问预算能动哪里，再用铺板、滚墙回答范围。没有面积工程量，不沿用总价。',
                            '70 5570 9430 9970 12730 14930 17670'),
    '7682748535641031347': ('儿子给父母惊喜是开头，后面转向保护清运。公园挥手是出游铺垫，不是返家反应。',
                            '1170 2830 3930 9100 13830 18230 20430'),
    '7709822579229749449': ('反例：字幕说不用砸，镜头却在砸砖。批刮动作到后面才出现，省钱说法也没有账单支撑。',
                            '2830 3300 4530 4700 8270'),
    '7712792854116325706': ('反例：问多少钱，最后转邀约，没有报数。不要把销售反问当作答了报价。',
                            '3330 5970 7200 9430 10330 12470'),
    '7716518700949772954': ('反例：客餐厅环拍只是祝福互动的底画。没有住户取舍和现场行动，不能当案例揭晓。',
                            '70 4470 7770 12170'),
    '7663072886776975795': ('分清购房款和翻新预算。看冰箱旁的开放格和高柜如何回答收纳，不替厨卫验收。',
                            '70 12170 14930 19330 22767 28067 38030'),
    '7664185637235905754': ('首屏和正文两笔金额都不一致，别当成交价。舞台反应不是屋主答话，门边记录才是接手。',
                            '70 5070 7770 18600 19030 20200 25200'),
    '7669373778678570459': ('第一桶金买下自己的家。拉尺、选材再亮相客餐厅，法式风格看得见，厨卫除味没回拍。',
                            '70 10830 16233 19870 21370 23933 28130'),
    '7670123286453479305': ('返乡养老，后台找上门。看杂物如何占了水槽边，再看厨柜、衣柜和客厅空地分别答什么。',
                            '1170 6130 10530 13830 16570 21670 22070 25600 30330 34170'),
    '7671617807385385563': ('不想再租，买了三楼。窗边查看接虚焦施工，短走拍能认出木色和布局，不能证明环保达标。',
                            '70 6830 10400 13270 15470 19330 20400 22400'),
    '7674017575563464818': ('店主出游，先看理发店工位和灯光，再讲平时怎样遮护、清场。别把每个工地都说成本店。',
                            '630 3370 7770 8870 12730 17130 19330'),
}

# A serial alone is not a stable identity across exports. Match the pair from the index.
_EXPORT = re.compile(r'(\d{3}) (\d{4}-\d{2}-\d{2})(?= |$)')
_ALIASES = {'旁白揭晓': '住户揭晓', '故事推广': '有主人故事的推广', '反面例证': '反例',
            '反面教材': '反例', '反面案例': '反例', '无旁白': '仅字', '小情侣': '情侣'}


def _terms(query, labels):
    # Keep unknown words for filename searches. Split joined Chinese tags longest first.
    for phrase, tag in _ALIASES.items():
        query = query.replace(phrase, tag)
    words = set(re.findall(r'\w+', query.casefold()))
    if not words:
        return set()
    vocabulary = {tag for label in labels for tag in label.split() if len(tag) >= 2}
    terms = set()
    for word in words:
        if word in vocabulary:
            terms.add(word)
            continue
        matches = sorted((tag for tag in vocabulary if tag in word), key=len, reverse=True)
        if not matches:
            terms.add(word)
        for tag in matches:
            if tag in word:
                terms.add(tag)
                word = word.replace(tag, ' ')
    return terms


def _index():
    works = json.loads((ROOT / 'assets' / 'works.json').read_text(encoding='utf-8-sig'))
    return works, {m.group(): number for number, tags in works.items() if (m := _EXPORT.match(tags))}


def archive_key(path):
    """Identify this export without saving its title or path in the edit history."""
    from hashlib import file_digest

    works, exports = _index()
    number = video_id(path)
    if not number and (match := _EXPORT.match(path.stem)):
        number = exports.get(match.group())
    if number in works and (prefix := _EXPORT.match(works[number])):
        return '#' + prefix[1]
    if number:
        return number
    with path.open('rb') as source:
        return file_digest(source, 'sha256').hexdigest()


def find(folder, query):
    works, exports = _index()
    labels = {number: works[number][len(prefix):].strip() for prefix, number in exports.items()}
    wanted = work_id(query)
    short = re.fullmatch(r'(?:片号\s*|#)?(\d{1,3})', query.strip())
    if short:
        serial = short[1].zfill(3)
        wanted = next((n for prefix, n in exports.items() if prefix.startswith(serial)), None)
        if not wanted:
            print('片号未收录在逐片参考索引中。查全目录请用 19 位作品号。')
            return
    terms = set() if wanted else _terms(query, labels.values())
    kinds = terms & {label.partition(' ')[0] for label in labels.values()} if terms else set()
    priority = {number: i for i, number in enumerate(_GUIDES)}
    known = set()
    local, remote = [], []

    def consider(number, path):
        if wanted:
            if wanted != number:
                return
        elif number in works and number not in labels:
            return
        label = labels.get(number, '')
        if kinds and label.partition(' ')[0] not in kinds:
            return
        if '反例' in terms and '反例' not in label:
            return
        # Published titles can contradict the film. Use filename hits as secondary
        # evidence, never to turn one reviewed story type into another.
        hits = sum(term in label for term in terms)
        score = hits
        if path and hits < len(terms):
            stem = path.stem.casefold()
            score += sum(term not in label and term in stem for term in terms)
        if terms and not score:
            return
        matches = local if path else remote
        matches.append(((score, hits), number, path))

    total = 0
    for path in sorted(media_files(folder, VIDEO)):
        total += 1
        number = video_id(path)
        if not number and (prefix := _EXPORT.match(path.stem)):
            number = exports.get(prefix.group())
            if not number and 1 <= int(prefix[1]) <= len(works):
                continue  # Unmapped archive export: don't infer its subject from the title.
        if number:
            if number in known:
                continue
            known.add(number)
        consider(number, path)

    print(f'离线选片｜本机旧作 {total} 条，账号目录 {len(works)} 条（按作品号查全库），'
          f'逐片参考 {len(labels)} 条。只查索引和文件名，未读视频。')
    def show(matches, limit):
        matches.sort(key=lambda row: (row[0], -priority.get(row[1], len(priority))), reverse=True)
        best = matches[0][0]
        for score, number, path in matches[:limit]:
            if score != best:
                break
            identity = f'作品号 {number} · ' if number else ''
            tags = works.get(number, '内容待核实')
            source = '本机' if path else '仅目录，非本地文件'
            if score[0] > score[1]:
                source += '（含文件名命中，题名不作实证）'
            location = path or f'https://www.douyin.com/video/{number}'
            print(f'{source} · {identity}{tags}\n  {location}')
            if number in _GUIDES:
                advice, points = _GUIDES[number]
                print(f'  看点 · {advice}')
                if path:
                    print(f'  需看样片才 scan 此文件，原版关键帧 --at {points}')
        return best

    best = show(local, 3) if local else None
    if not best or best < (len(terms), len(terms)):
        for number in works:
            if number not in known:
                consider(number, None)
        if remote and (not best or any(row[0] > best for row in remote)):
            show(remote, 2)
    if not local and not remote:
        print('没有匹配的参考。按本次实拍选题，不拿不相关的案例替代。')
        return
    print('只借讲法；同户、授权和本次条件另核。旧作的价格、工期、补贴或服务承诺不沿用。')
