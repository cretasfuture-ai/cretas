"""独立提取显式参数，将可验证字面量固定在中文桥接中。"""

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
import re


DATE_WORDS = {
    'yesterday': 'day-1', 'ieri': 'day-1', '昨天': 'day-1', '昨日': 'day-1',
    'last week': 'week-1', 'settimana scorsa': 'week-1', '上周': 'week-1', '上週': 'week-1', '上星期': 'week-1',
    'this week': 'week0', 'questa settimana': 'week0', '这周': 'week0', '本周': 'week0', '本週': 'week0',
    '这个星期': 'week0',
    'last month': 'month-1', 'mese scorso': 'month-1', '上月': 'month-1', '上个月': 'month-1',
    'last 7 days': 'past7', 'last seven days': 'past7', 'ultimi 7 giorni': 'past7',
    'ultimi sette giorni': 'past7', '最近7天': 'past7', '最近七天': 'past7',
    '过去7天': 'past7', '过去七天': 'past7', '過去7天': 'past7', '過去七天': 'past7',
}
DATE_ZH = {'day-1': '昨天', 'week-1': '上周', 'week0': '本周', 'month-1': '上月', 'past7': '最近7天'}
UNITS = {
    'kg': '千克', 'kilogram': '千克', 'kilograms': '千克', 'chilogrammi': '千克', '千克': '千克', '公斤': '千克',
    'case': '箱', 'cases': '箱', 'cartone': '箱', 'cartoni': '箱', '箱': '箱',
    '条': '条', '盒': '盒',
}
NEGATIONS = {
    'do not': '不要', "don't": '不要', '别': '不要', '不要': '不要',
    'wasn\'t clear': '没说清', 'non mi sono spiegato bene': '没说清', '没说清': '没说清', '没说清楚': '没说清',
    'non torna': '有点不对', 'looks off': '有点不对', '有点不对': '有点不对', '不对': '有点不对',
}


def words(keys):
    escaped = (re.escape(key) for key in sorted(keys, key=len, reverse=True))
    return '(?<![A-Za-z])(?:' + '|'.join(escaped) + ')(?![A-Za-z])'


@dataclass(frozen=True)
class Field:
    kind: str
    raw: str
    value: str
    bridge: str
    start: int
    end: int


def window(key, now):
    monday = now - timedelta(days=now.weekday())
    month = now.replace(day=1)
    last = month - timedelta(days=1)
    ranges = {
        'day-1': (now - timedelta(days=1), now), 'week-1': (monday - timedelta(days=7), monday),
        'week0': (monday, monday + timedelta(days=7)), 'month-1': (last.replace(day=1), month),
        'past7': (now - timedelta(days=7), now),
    }
    start, end = ranges[key]
    return f'{start.isoformat()}/{end.isoformat()}'


def fields(text, locale, now, entities):
    spans = []

    def add(match, kind, value, bridge=None):
        if not any(f.start < match.end() and match.start() < f.end for f in spans):
            spans.append(Field(kind, match[0], value, bridge if bridge is not None else match[0],
                               match.start(), match.end()))

    for match in re.finditer(r'(?<!\d)\d{4}-\d{2}-\d{2}(?!\d)|\b[A-Z]{2,}[A-Z0-9]*-[A-Z0-9]+(?:-[A-Z0-9]+)*\b', text):
        if match[0][0].isdigit():
            try:
                start = date.fromisoformat(match[0])
            except ValueError:
                add(match, 'unresolved', match[0])
                continue
            add(match, 'date', f'{start}/{start + timedelta(days=1)}')
        else:
            add(match, 'entity', match[0])
    for match in re.finditer(words(DATE_WORDS), text, re.IGNORECASE):
        key = DATE_WORDS[match[0].lower()]
        add(match, 'date', window(key, now), DATE_ZH[key])
    aliases = {alias.casefold(): value for value, names in entities.items() for alias in names}
    if aliases:
        for match in re.finditer(words(aliases), text, re.IGNORECASE):
            canonical = aliases[match[0].casefold()]
            add(match, 'entity', canonical, canonical)
    for match in re.finditer(words(NEGATIONS), text, re.IGNORECASE):
        value = NEGATIONS[match[0].lower()]
        add(match, 'negation', value, value)
    for match in re.finditer(r'(?<!\d)(?<!\d[.,])\d+(?:[.,]\d+)*', text):
        # 只有该语种的小数点形态在这里才归一化。分组与歧义数值保留字面。
        separator = ',' if locale == 'it-IT' else '.'
        opposite = '.' if separator == ',' else ','
        if opposite in match[0] or match[0].count(separator) > 1:
            add(match, 'unresolved', match[0])
            continue
        value = str(Decimal(match[0].replace(',', '.')))
        add(match, 'quantity', value, value)
    for match in re.finditer(words(UNITS), text, re.IGNORECASE):
        if not re.search(r'(?:\d|这|那|\bthis|\bquest[oa])\s*$', text[:match.start()], re.IGNORECASE):
            continue  # 单独的「纸箱／cartoni」可指物料名，不能凭单位词当作数量。
        unit = UNITS[match[0].lower()]
        add(match, 'unit', unit, unit)
    return sorted(spans, key=lambda f: f.start)


def constrained(text, spans, translate):
    """只翻译保护片段之间的原文，逐字放回归一后的显式字段。"""
    end = 0
    segments = []
    slots = []
    for span in spans:
        segments.append(text[end:span.start].strip())
        slots.append(span.bridge)
        end = span.end
    segments.append(text[end:].strip())
    pieces = [s for s in segments if s and any(c.isalnum() for c in s)]
    translations = translate(pieces) if pieces else []
    if len(translations) != len(pieces):
        raise ValueError('机翻片段数量不匹配')
    translated = iter(translations)
    assembled = []
    untranslated = []
    for index, segment in enumerate(segments):
        if segment:
            value = next(translated) if any(c.isalnum() for c in segment) else segment
            if not value.strip():
                # 防止片段被丢弃。保留原语供识别，并在原始读数中明确标记。
                untranslated.append(segment)
                value = segment
            assembled.append(value)
        if index < len(slots):
            assembled.append(slots[index])
    return ' '.join(assembled), untranslated
