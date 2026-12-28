"""Validate one household's reveal edit. Store references to rows, not a second timeline."""

import re


# A time card should carry the elapsed time, not pause a reveal to announce a price.
_DURATION = re.compile(r'[\d一二三四五六七八九十百两半几][来多]?个?半?(?:小时|工作日|天|日|周|星期|月|年)')
_PRICE = re.compile(r'人民币|[¥￥]|[\d零〇一二两三四五六七八九十百千]\s*(?:万|[wW元]|块钱)|[\d百千]\s*块')


def reveal_ms(plan):
    if 'story' not in plan:
        return None
    return plan['shots'][plan['story']['reveal_shot'] - 2][0]


def _index(value, low, high, label):
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f'story.{label} 应为 {low}–{high} 的整数序号，从 1 开始')
    return value


def validate_story(plan):
    shots, cues = plan['shots'], plan['cues']
    cards = [i for i, row in enumerate(shots, 1) if row[1] == '@bridge']
    if 'story' not in plan:
        if cards or isinstance(plan.get('music'), dict):
            raise ValueError('专用揭晓字卡和分段音乐需要 story，按真实同户信息填写')
        return

    story = plan['story']
    fields = {'basis', 'problem_shot', 'visit_shot', 'reply', 'answers', 'opening_end', 'needs', 'bridge', 'reveal_shot'}
    if not isinstance(story, dict) or story.keys() - fields:
        raise ValueError('story 应为对象，只支持：' + '、'.join(sorted(fields)))
    if not isinstance(story.get('basis'), str) or not story['basis'].strip():
        raise ValueError('请在 story.basis 写明这户的资料来源、住户为什么作此选择和怎么找来的；未知不编')
    if not isinstance(plan.get('music'), dict):
        raise ValueError('住户揭晓需要分段 music：讲述的 bed 和成品的 reveal')
    reveal = _index(story.get('reveal_shot'), 3, len(shots), 'reveal_shot')
    start = reveal_ms(plan)
    if cues[-1][1] > start:
        raise ValueError('成品亮相前收完最后一句和字幕；不要盖住第一眼结果')

    # A generated card occupies its own shot. It must never cover a room or consume a source frame.
    real_end = reveal - 1
    last = len(cues)
    if 'bridge' in story:
        bridge = _index(story['bridge'], max(2, last - 1), last, 'bridge')
        if cards != [real_end] or shots[real_end - 1][2] or shots[real_end - 2][0] != cues[bridge - 1][0]:
            raise ValueError('story.bridge 要从揭晓前唯一的 @bridge 镜头起点开始，入点为 0，留一至两句')
        if any(row[2] == '原声' for row in cues[bridge - 1:]):
            raise ValueError('@bridge 没有原声；用配音或仅字')
        if any(_PRICE.search(row[3]) for row in cues[bridge - 1:]):
            raise ValueError('@bridge 不用黑卡报价，把金额放在客户做选择的实拍里')
        if not _DURATION.search(cues[bridge - 1][3]):
            raise ValueError('@bridge 首句要交代有依据的用时。价格和需求放回实拍；'
                             '没有工期就去掉黑卡和 story.bridge，从人物行动直接切成品，不编天数')
        last = bridge - 1
        real_end -= 1
    elif cards:
        raise ValueError('@bridge 必须标出 story.bridge 的起始字幕序号')

    problem = _index(story.get('problem_shot'), 1, real_end, 'problem_shot')
    visit = _index(story.get('visit_shot'), 1, real_end, 'visit_shot')
    if problem == visit:
        raise ValueError('请分别标出看得清旧况的镜头和人物具体行动的镜头')
    groups = []
    opening = 0
    if 'opening_end' in story:
        opening = _index(story['opening_end'], 2, min(6, last), 'opening_end')
        groups.append((1, opening))
    if 'needs' in story:
        pair = story['needs']
        if not isinstance(pair, list) or len(pair) != 2:
            raise ValueError('story.needs 用 [起始字幕序号, 末条字幕序号] 标出一组要求')
        first = _index(pair[0], opening + 1, last - 1, 'needs 起始')
        end = _index(pair[1], first + 1, min(first + 4, last), 'needs 结束')
        groups.append((first, end))
    if 'bridge' in story:
        groups.append((last + 1, len(cues)))
    occupied = [(cues[a - 1][0], cues[b][0] if b < len(cues) else start) for a, b in groups]
    for key in ('titles', 'stickers'):
        overlays = plan.get(key, [])
        if not isinstance(overlays, list):
            raise ValueError(f'{key} 须为列表')
        for row in overlays:
            if key == 'titles':
                if not isinstance(row, list) or len(row) != 5 or any(type(t) is not int for t in row[:2]):
                    raise ValueError('标题需要起止毫秒、位置、文字和提色词')
                a, b = row[:2]
            else:
                if not isinstance(row, dict) or any(type(row.get(k)) is not int for k in ('start_ms', 'duration_ms')):
                    raise ValueError('贴纸需要开始毫秒和持续毫秒')
                a = row['start_ms']
                b = a + row['duration_ms']
            if b > start or any(a < right and b > left for left, right in occupied):
                raise ValueError(f'{key} 不应盖在叠字、需求、转场或成品上')

    links = story.get('answers')
    if not isinstance(links, list) or not links:
        raise ValueError('story.answers 需配对 [需求的字幕序号, 能看到结果的成品镜头序号]')
    for link in links:
        if not isinstance(link, list) or len(link) != 2:
            raise ValueError('story.answers 的每条对应关系需要两个序号')
        _index(link[0], 1, last, 'answers 需求字幕')
        _index(link[1], reveal, len(shots), 'answers 成品镜头')

    # Point to what the host actually says, not a comment attached to a shot.
    reply = story.get('reply')
    if type(reply) is not int or not max(2, opening + 1) <= reply <= last:
        raise ValueError('story.reply 要指向开头后、过门前，小情回应这户难处的那一句字幕序号')
    if ('needs' in story and first <= reply <= end) or any(reply == i for i, _ in links):
        raise ValueError('story.reply 不能拿住户提要求的那一行当作小情的回应')
    if cues[reply - 1][2] == '仅字' and any(c[2] != '仅字' for c in cues):
        raise ValueError('有声故事的 story.reply 要听得到，不能只在画面打字')


def evidence(plan):
    """Expose the exact claims and replay points for a separate editorial review."""
    s, cuts = plan['story'], plan['shots']

    def shot(n):
        end, _, _, note = cuts[n - 1]
        return {'shot': n, 'start_ms': cuts[n - 2][0] if n > 1 else 0, 'end_ms': end, 'note': note}

    def action(n):
        # The shot note can say "measuring" while the viewer still hears about the owner.
        # Show the actual overlapping words after timing, not the writer's intent.
        item = shot(n)
        start, end = item['start_ms'], item['end_ms']
        item['cues'] = [
            {'cue': i, 'at_ms': max(start, a), 'until_ms': min(end, b), 'text': text}
            for i, (a, b, _, text) in enumerate(plan['cues'], 1) if a < end and b > start
        ]
        return item

    reply = s['reply']
    a, b, _, text = plan['cues'][reply - 1]
    return {'basis': s['basis'], 'problem': action(s['problem_shot']), 'visit': action(s['visit_shot']),
            'reply': {'cue': reply, 'at_ms': a, 'until_ms': b, 'text': text},
            'reveal_ms': reveal_ms(plan), 'result_ms': cuts[-1][0] - reveal_ms(plan),
            'answers': [{'cue': i, 'claim': plan['cues'][i - 1][3], **shot(n)} for i, n in s['answers']]}
