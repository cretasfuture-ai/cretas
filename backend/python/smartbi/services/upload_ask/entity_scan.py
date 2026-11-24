"""Lexical evidence only. Offsets always refer to the original question."""
import calendar
import re
from dataclasses import dataclass
from datetime import date
from difflib import SequenceMatcher
from unicodedata import normalize

from .schema_card import numeric

MONTHS = dict(zip(
    ("january february march april may june july august september october november december "
     "gennaio febbraio marzo aprile maggio giugno luglio agosto settembre ottobre novembre dicembre").split(),
    list(range(1, 13)) * 2,
))
# Entity: ISO/Chinese/English/Italian calendar date or calendar month.
CALENDAR = re.compile(
    r"(?<![\d-])(?P<iso>\d{4})[-/](?P<m>\d{1,2})(?:[-/](?P<d>\d{1,2}))?(?!\d)"
    r"|(?:(?P<zh>\d{4})\s*年\s*)?(?P<zm>\d{1,2})\s*月(?:\s*(?P<zd>\d{1,2})\s*[日号])?"
    r"|\b(?:(?P<id>\d{1,2})\s+)?(?P<month>" + "|".join(MONTHS) +
    r")\b(?:\s+(?P<ed>\d{1,2})(?:st|nd|rd|th)?\b)?(?:,?\s+(?P<year>\d{4})\b)?", re.I,
)
# Entity: separator between the endpoints of a calendar interval.
INTERVAL = re.compile(r"\s*(?:至|到|–|—|-|to|through|until|al|a|and)\s*", re.I)
# Entity: elided first day in a range sharing a month (1 al 3 febbraio).
FIRST_DAY = re.compile(r"(?<!\d)(\d{1,2})\s*(?:al|to|–|—|至|到)\s*$", re.I)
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
    return re.finditer(re.escape(literal), text, re.I)


def _width_normalized(text):
    """Preserve offsets while recognizing full-width legacy codes."""
    chars = (normalize("NFKC", char) for char in text)
    return "".join(new if len(new) == 1 else old for old, new in zip(text, chars))


def _word_continuation(a, b):
    return a.isascii() and b.isascii() and a.isalnum() and b.isalnum()


def _bounded(text, start, end):
    return not ((start and _word_continuation(text[start-1], text[start])) or
                (end < len(text) and _word_continuation(text[end-1], text[end])))


def _period(match, years):
    year = match["iso"] or match["zh"] or match["year"]
    month = int(match["m"] or match["zm"] or MONTHS[match["month"].lower()])
    day = match["d"] or match["zd"] or match["id"] or match["ed"]
    if year is None and len(years) != 1:
        return None
    year = int(year or next(iter(years)))
    try:
        first = date(year, month, int(day or 1))
        return first, date(year, month, int(day or calendar.monthrange(year, month)[1]))
    except ValueError:
        return None


def scan(question, card, *, locale="en-US"):
    years = {int(day[:4]) for col in card.columns for day in col.date_range}
    hits = []

    def add(start, end, priority, kind, value, options=(), unit=""):
        hits.append((start, end, priority, kind, value, tuple(options), unit))

    periods = list(CALENDAR.finditer(question))
    i = 0
    while i < len(periods):
        a = b = periods[i]
        if i+1 < len(periods) and INTERVAL.fullmatch(question[a.end():periods[i+1].start()]):
            i += 1
            b = periods[i]
        lo, hi = _period(a, years), _period(b, years)
        start = a.start()
        first = FIRST_DAY.search(question[:start]) if a == b and a["id"] else None
        if first and lo:
            start = first.start()
            try:
                lo = (lo[0].replace(day=int(first[1])), lo[1])
            except ValueError:
                lo = None
        add(start, b.end(), 2, "date", (lo[0], hi[1]) if lo and hi and lo[0] <= hi[1] else None)
        i += 1

    fields = card.fields
    values = {}
    for c in card.columns:
        for v in c.values:
            values.setdefault(v, []).append((c.name, v))

    def literal(start, end, raw, quoted=False):
        cols = [n for n in fields if n.casefold() == raw.casefold()]
        options = [(n, v) for v, pairs in values.items() if raw.casefold() == v.casefold() for n, v in pairs]
        if cols:
            add(start, end, 0, "column", cols[0], options)
        elif options:
            add(start, end, 1, "value", raw, options)
        elif quoted:
            opts = [p for v, pairs in values.items() if raw.casefold() in v.casefold() for p in pairs]
            add(start, end, 1, "literal", raw, opts)

    for m in QUOTED.finditer(question):
        literal(m.start(), m.end(), next(v for v in m.groups() if v is not None), True)
    for n in fields:
        for m in literal_matches(question, n):
            if _bounded(question, *m.span()):
                add(*m.span(), 0, "column", n, values.get(n, ()))
    key_question = _width_normalized(question)
    for v, options in values.items():
        for m in literal_matches(key_question, _width_normalized(v)):
            if _bounded(question, *m.span()):
                add(*m.span(), 1, "value", v, options)
    def threshold(raw):
        comma_fraction = locale == "it-IT" or ("," in raw and len(raw.rsplit(",", 1)[1]) != 3)
        return numeric(raw.replace(",", ".") if comma_fraction else raw)

    ranges = list(THRESHOLD_RANGE.finditer(question))
    for m in ranges:
        unit = "℃" if m["unit"] == "度" else m["unit"]
        add(*m.span("lo"), 2, "number", threshold(m["lo"]), unit=unit)
        add(m.start("hi"), m.end(), 2, "number", threshold(m["hi"]), unit=unit)
    for m in THRESHOLD.finditer(question):
        if not any(r.start() <= m.start() < r.end() for r in ranges):
            add(*m.span(), 2, "number", threshold(m["n"] or m["bare"]), unit=m["u"] or m["unit"] or "")
    for m in CODE.finditer(key_question):
        add(*m.span(), 3, "code", m[0].removeprefix("#"))

    # Retain partial value candidates without interpreting the surrounding sentence.
    partials = {}
    column_spans = {(start, end) for start, end, _, kind, *_ in hits if kind == "column"}
    for v, options in values.items():
        if len(v) < 3:
            continue
        for m in SequenceMatcher(None, question.lower(), v.lower(), autojunk=False).get_matching_blocks():
            end = m.a + m.size
            if (end <= len(question) and 2 <= m.size < len(v) and _bounded(question, m.a, end)
                    and question[m.a:end].strip().replace(" ", "").isalpha()):
                partials.setdefault((m.a, end), []).extend(options)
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
