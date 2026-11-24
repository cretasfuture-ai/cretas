"""Lexical evidence only. Offsets always refer to the original question."""
import calendar
import re
from dataclasses import dataclass
from datetime import date
from difflib import SequenceMatcher

from .normalization import canonical, latin_name_boundary, with_offsets
from .resources import DATE_JOINERS, ELIDED_DATE_JOINERS, MONTHS, NUMBER_SEPARATORS
from .schema_card import numeric

MONTH_NUMBERS = {name: month for names in MONTHS.values() for month, name in enumerate(names, 1)}
# Entity: ISO/Chinese/English/Italian calendar date or calendar month.
CALENDAR = re.compile(
    r"(?<![\d-])(?P<iso>\d{4})[-/](?P<m>\d{1,2})(?:[-/](?P<d>\d{1,2}))?(?!\d)"
    r"|(?:(?P<zh>\d{4})\s*年\s*)?(?P<zm>\d{1,2})\s*月(?:\s*(?P<zd>\d{1,2})\s*[日号])?"
    r"|\b(?:(?P<id>\d{1,2})\s+)?(?P<month>" + "|".join(MONTH_NUMBERS) +
    r")\b(?:\s+(?P<ed>\d{1,2})(?:st|nd|rd|th)?\b)?(?:,?\s+(?P<year>\d{4})\b)?", re.I,
)
# Entity: separator between the endpoints of a calendar interval.
INTERVAL = re.compile(r"\s*(?:" + "|".join(map(re.escape, DATE_JOINERS)) + r")\s*", re.I)
# Entity: elided first day in a range sharing a month (1 al 3 febbraio).
FIRST_DAY = re.compile(r"(?<!\d)(\d{1,2})\s*(?:" + "|".join(map(re.escape, ELIDED_DATE_JOINERS)) + r")\s*$", re.I)
# Entity: quoted identifier or literal value.
QUOTED = re.compile(r"""「([^」]+)」|『([^』]+)』|«([^»]+)»|“([^”]+)”|"([^"]+)"|'([^']+)'|\x60([^\x60]+)\x60""")
# Entity: alphanumeric product or batch code with at least one letter and one digit.
CODE = re.compile(r"(?<![A-Za-z0-9])#?(?=[A-Za-z0-9_-]*[A-Za-z])(?=[A-Za-z0-9_-]*\d)[A-Za-z0-9]+(?:[-_][A-Za-z0-9]+)*(?![A-Za-z0-9])")
# Entity: numeric threshold with a comparison or a physical unit.
THRESHOLD = re.compile(
    r"(?P<cmp>>=|<=|≥|≤|>|<|超过|高于|低于|大于|小于|至少|至多|\b(?:over|above|below|under|at least|at most|oltre|sopra|sotto|almeno))"
    r"\s*(?P<n>[+-]?\d+(?:[.,]\d+)?)\s*(?P<u>kg|°C|℃|%|分钟|minuti|minutes|件)?"
    r"|(?<![A-Za-z0-9])(?P<bare>[+-]?\d+(?:[.,]\d+)?)\s*(?P<unit>kg|°C|℃|%|分钟|minuti|minutes|件)", re.I,
)
# Entity: two numerical threshold bounds stated with one trailing unit.
THRESHOLD_RANGE = re.compile(
    r"(?<![\d-])(?P<lo>[+-]?\d+(?:[.,]\d+)?)\s*(?:至|到|–|—|\bto\b|\ba\b)"
    r"\s*(?P<hi>[+-]?\d+(?:[.,]\d+)?)\s*(?P<unit>°C|℃|度|kg|%|分钟|minuti|minutes|件)", re.I,
)
# Entity: complete numeric calendar date in day/month/year or month/day/year presentation.
LOCAL_DATE = re.compile(r"(?<![\d/-])(?P<first>\d{1,2})[./-](?P<second>\d{1,2})[./-](?P<year>\d{4})(?![\d/-])")
# Entity: a decimal literal with optional grouping and exponent.
NUMBER = re.compile(r"(?<!\d)[+-]?(?:\d{1,3}(?: \d{3})+|\d+)(?:[.,]\d+)*(?:e[+-]?\d+)?(?!\d)", re.I)
# Entity: recognized physical unit directly after a quantity.
UNIT_SUFFIX = re.compile(r"\s*(kg/h|kg|g|minuti|minutes?|min|°c|%|分钟|件|箱|公斤)(?![a-z])")


@dataclass(frozen=True)
class Entity:
    id: str
    kind: str
    start: int
    end: int
    quote: str
    value: object
    candidates: tuple[tuple[str, str], ...] = ()
    unit: str = ""


def literal_matches(text, literal):
    # Entity: escaped literal column name or table value, including overlapping spellings.
    return re.finditer(re.escape(literal), text)


def _period(match, years):
    year = match["iso"] or match["zh"] or match["year"]
    month = int(match["m"] or match["zm"] or MONTH_NUMBERS[match["month"].casefold()])
    day = match["d"] or match["zd"] or match["id"] or match["ed"]
    if year is None and len(years) != 1:
        return None
    year = int(year or next(iter(years)))
    try:
        first = date(year, month, int(day or 1))
        return first, date(year, month, int(day or calendar.monthrange(year, month)[1]))
    except ValueError:
        return None


def _decimal_values(raw, locale, aliases):
    text = raw.replace(" ", "")
    orders = (locale,) if not aliases else (locale, *NUMBER_SEPARATORS)
    for lang in dict.fromkeys(orders):
        group, point = NUMBER_SEPARATORS[lang]
        integer, _, fraction = text.partition(point)
        integer = integer.lstrip("+-")
        if group in fraction:
            continue
        if group in integer and any(len(chunk) != 3 for chunk in integer.split(group)[1:]):
            continue
        if (value := numeric(text.replace(group, "").replace(point, "."))) is not None:
            yield value


def unit_spans(text, typed):
    normalized = with_offsets(text)
    ends = {b for _, b, (kind, _) in typed if kind == "number"}
    ranges = set()
    for start, span in enumerate(normalized.spans):
        if span[0] not in ends:
            continue
        match = UNIT_SUFFIX.match(normalized.text, start)
        if match:
            ranges.add(normalized.original(*match.span(1)))
    return ranges


def typed_literals(text, locale, *, aliases=True):
    normalized = with_offsets(text)
    value_text = normalized.text
    dates = []
    for match in CALENDAR.finditer(value_text):
        bounds = _period(match, set())
        if bounds and bounds[0] == bounds[1]:
            dates.append(match.span())
            yield *normalized.original(*match.span()), ("date", bounds[0])
    for match in LOCAL_DATE.finditer(value_text):
        if any(match.start() < b and a < match.end() for a, b in dates):
            continue
        a, b, year = map(int, match.groups())
        orders = [(b, a), (a, b)] if locale != "en-US" else [(a, b), (b, a)]
        for month, day in orders:
            try:
                current = date(year, month, day)
            except ValueError:
                continue
            dates.append(match.span())
            yield *normalized.original(*match.span()), ("date", current)
            if not aliases:
                break
    for match in NUMBER.finditer(value_text):
        if any(match.start() < b and a < match.end() for a, b in dates):
            continue
        for value in _decimal_values(match[0], locale, aliases):
            yield *normalized.original(*match.span()), ("number", value)


def scan(question, card, *, locale="en-US"):
    years = {int(day[:4]) for col in card.columns for day in col.date_range}
    hits = []

    def add(start, end, priority, kind, value, options=(), unit=""):
        hits.append((start, end, priority, kind, value, tuple(options), unit))

    normalized = with_offsets(question)
    key_question = normalized.text
    periods = list(CALENDAR.finditer(key_question))
    i = 0
    while i < len(periods):
        a = b = periods[i]
        if i+1 < len(periods) and INTERVAL.fullmatch(key_question[a.end():periods[i+1].start()]):
            i += 1
            b = periods[i]
        lo, hi = _period(a, years), _period(b, years)
        start = a.start()
        first = FIRST_DAY.search(key_question[:start]) if a == b and a["id"] else None
        if first and lo:
            start = first.start()
            try:
                lo = (lo[0].replace(day=int(first[1])), lo[1])
            except ValueError:
                lo = None
        add(*normalized.original(start, b.end()), 2, "date", (lo[0], hi[1]) if lo and hi and lo[0] <= hi[1] else None)
        i += 1
    calendar_spans = [(a, b) for a, b, _, kind, *_ in hits if kind == "date"]
    for a, b, (kind, value) in typed_literals(question, locale, aliases=False):
        if kind == "date" and not any(a < y and x < b for x, y in calendar_spans):
            add(a, b, 2, kind, (value, value))
            calendar_spans.append((a, b))

    fields = card.fields
    values = {}
    for c in card.columns:
        for v in c.values:
            values.setdefault(v, []).append((c.name, v))

    def literal(start, end, raw, quoted=False):
        cols = [n for n in fields if canonical(n) == canonical(raw)]
        options = [(n, v) for v, pairs in values.items() if canonical(raw) == canonical(v) for n, v in pairs]
        if cols:
            add(start, end, 0, "column", cols[0], options)
        elif options:
            add(start, end, 1, "value", raw, options)
        elif quoted:
            opts = [p for v, pairs in values.items() if canonical(raw) in canonical(v) for p in pairs]
            add(start, end, 1, "literal", raw, opts)

    for m in QUOTED.finditer(question):
        literal(m.start(), m.end(), next(v for v in m.groups() if v is not None), True)
    code_spans = []
    for value in values:
        key = canonical(value)
        if CODE.fullmatch(key):
            code_spans.extend(normalized.original(*m.span()) for m in literal_matches(key_question, key))
    boundaries = {p for span in (*calendar_spans, *code_spans) for p in span}

    def bounded(a, b):
        return latin_name_boundary(question, a, b, boundaries)

    def value_boundary(a, b):
        if bounded(a, b):
            return True
        # A code not in the table can start immediately after a Latin name.
        # Use the visible code shape as evidence, not as a selected filter.
        if b < len(question) and (question[b].isupper() or question[b].isdigit()):
            tail = with_offsets(question[b:])
            suffix = CODE.match(tail.text)
            if suffix and latin_name_boundary(question, a, b, boundaries | {b}):
                _, length = tail.original(*suffix.span())
                add(b, b + length, 3, "code", question[b:b + length])
                return True
        return False

    for n in fields:
        for m in literal_matches(key_question, canonical(n)):
            span = normalized.original(*m.span())
            if bounded(*span):
                add(*span, 0, "column", n, values.get(n, ()))
    for v, options in values.items():
        for m in literal_matches(key_question, canonical(v)):
            span = normalized.original(*m.span())
            if value_boundary(*span):
                add(*span, 1, "value", v, options)
    def threshold(raw):
        return next(_decimal_values(raw, locale, aliases=True), None)

    ranges = list(THRESHOLD_RANGE.finditer(question))
    for m in ranges:
        unit = "℃" if m["unit"] == "度" else m["unit"]
        add(*m.span("lo"), 2, "number", threshold(m["lo"]), unit=unit)
        add(m.start("hi"), m.end(), 2, "number", threshold(m["hi"]), unit=unit)
    for m in THRESHOLD.finditer(question):
        if not any(r.start() <= m.start() < r.end() for r in ranges):
            add(*m.span(), 2, "number", threshold(m["n"] or m["bare"]), unit=m["u"] or m["unit"] or "")
    for m in CODE.finditer(key_question):
        a, b = normalized.original(*m.span())
        if not any(a < y and x < b for x, y in calendar_spans):
            add(a, b, 3, "code", question[a:b].removeprefix("#"))

    # Retain partial value candidates without interpreting the surrounding sentence.
    partials = {}
    column_spans = {(start, end) for start, end, _, kind, *_ in hits if kind == "column"}
    for v, options in values.items():
        if len(v) < 3:
            continue
        key = canonical(v)
        for m in SequenceMatcher(None, key_question, key, autojunk=False).get_matching_blocks():
            if 2 <= m.size < len(key):
                a, b = normalized.original(m.a, m.a + m.size)
                if bounded(a, b) and question[a:b].strip().replace(" ", "").isalpha():
                    partials.setdefault((a, b), []).extend(options)
    for (start, end), options in partials.items():
        if (start, end) in column_spans:
            continue
        add(start, end, 4, "partial", question[start:end], options)

    # Collapse only duplicate interpretations of the same span. Distinct name
    # spans survive nesting, including a name inside a date or a quoted phrase.
    selected = {}
    for hit in sorted(hits, key=lambda h: h[2]):
        start, end, priority, kind, value, opts, unit = hit
        key = (start, end)
        if key not in selected:
            selected[key] = hit
        elif opts:
            a, b, p, k, v, previous, u = selected[key]
            selected[key] = (a, b, p, k, v, tuple(dict.fromkeys((*previous, *opts))), u)
    return tuple(Entity(f"E{i}", k, a, b, question[a:b], val, opts, u)
                 for i, (a, b, _, k, val, opts, u) in enumerate(sorted(selected.values()), 1))
