"""Verify free-form general-analysis answers against the selected source."""
from __future__ import annotations

import math
import re
from decimal import Decimal
from fractions import Fraction

import pandas as pd

from smartbi.services.row_level_qa import ExecResult, _to_num, append_program_correction


ANSWER_RULES = (
    "\n无阈值、标准或目标数据时，只陈述观测范围和极值并说明缺少判定依据。"
    "分组数量、合计和占比必须来自同一数据范围的计算，不能从样本或无关统计推断。"
    "源表没有实施期限时不指定天数或截止日期。工厂作业人数称为作业人数。\n"
)

_THRESHOLD_FIELD = re.compile(
    r"阈值|标准(?!差|名称|编码)|目标(?!客户|产品|日期)|限值|上限|下限|规格限|\b(?:threshold|standard|target|specification limit|"
    r"upper limit|lower limit|soglia|standard|obiettivo|limite)\b", re.I,
)
_MEASUREMENT_FAMILIES = (
    re.compile(r"温湿度|温度|肉温|\btemperatur\w*\b", re.I),
    re.compile(r"温湿度|湿度|\b(?:humidity|umidità)\b", re.I),
    re.compile(r"时长|时间|分钟|\b(?:duration|time|durata|tempo)\b", re.I),
)
_JUDGMENT = re.compile(
    r"(?:(?:处于|保持在|均在|在|未超出|超出)(?:合理|正常|标准|可接受)范围(?:内|外)?|没有问题|"
    r"未见明显异常波动|未见明显异常|不?符合(?:工艺)?标准|"
    r"(?:均|都)?(?:无异常|正常|异常值|异常|未达标|达标|未超标|超标|不?合格)(?!率|品|件数|批次|人数|记录)|"
    r"\b(?:within|outside|in) (?:the )?(?:(?:normal|acceptable|specified|expected) )?(?:range|limits?)\b|"
    r"\b(?:no (?:significant )?(?:anomal(?:y|ies)|abnormalities)|abnormal|normal|anomalous|"
    r"(?:meets?|misses?|exceeds?|below|above) (?:the )?(?:target|standard|limit)|"
    r"(?:within|out of) spec(?:ification)?|no issues|acceptable|compliant|noncompliant)\b|"
    r"\b(?:rientr\w+ nella norma|fuori norma|nei limiti|fuori (?:dai )?limiti|"
    r"(?:nessun[ae]? )?anomal(?:o|a|i|e|ia|ie)|normal[ei]|regolar[ei]|(?:non )?conform[ei]|nella norma|fuori specifica|"
    r"non presenta problemi|accettabil[ei]|(?:supera|raggiunge) (?:la soglia|il limite|l'obiettivo))\b)", re.I,
)
_NO_BASIS = re.compile(
    r"无法(?:判断|判定|评估)|不能判断|不足以(?:判断|判定)|(?:缺少|未提供|未给出).{0,10}(?:阈值|标准|目标)|"
    r"cannot (?:determine|assess)|no (?:threshold|standard)|"
    r"impossibile|non (?:è possibile|si può)|manca (?:una|la) soglia", re.I,
)
_ASSESSMENT_QUESTION = re.compile(
    r"有无异常|是否.{0,12}(?:正常|异常|达标|超标)|是否符合|\b(?:is|are|any)\b[^?]{0,60}"
    r"\b(?:normal|abnormal|anomal(?:y|ies)|within limits)\b|\b(?:è|sono|ci sono)\b[^?]{0,60}"
    r"\b(?:nella norma|anomal(?:ie|ia)|nei limiti)\b", re.I,
)
_FACTORY = re.compile(r"车间|产线|生产|实产|机台|良品|工序|作业人数|\b(?:factory|production|workshop|reparto|produzione)\b", re.I)
_TRAFFIC = re.compile(r"客流量?|\b(?:foot traffic|customer traffic|affluenza (?:di clienti|dei clienti))\b", re.I)
_DEADLINE_FIELD = re.compile(r"期限|截止|计划日期|实施时长|试点天数|\b(?:deadline|due date|pilot duration|scadenza|durata)\b", re.I)
_PERIOD = (r"(?P<period>\d+\s*[-–]?\s*(?:个?工作日|天|周|个?月|days?|weeks?|months?|giorni|settimane|mesi)"
           r"(?:\s*(?:内|试点|pilot|pilota))?|\d{4}-\d{2}-\d{2}|(?:本|下)(?:周|月|季度)内?|"
           r"(?:next|this) (?:week|month|quarter)|la prossima settimana|il prossimo mese|立即|immediately|subito)")
_DEADLINE_LABEL = r"实施时间|实施时长|实施期限|试点时长|期限|时间窗口|duration|deadline|durata|scadenza"
_LABELLED_DEADLINE = re.compile(
    rf"(?:[，,；;]\s*)?\s*(?P<label_bold>\*\*)?(?:{_DEADLINE_LABEL})\s*(?:[:：为]\s*)?"
    rf"(?P<period_bold>\*\*)?{_PERIOD}(?(period_bold)\*\*)(?(label_bold)\*\*)", re.I,
)
_INLINE_DEADLINE = re.compile(
    rf"(?P<intro>实施\s*|为期\s*|在\s*|within\s+|for\s+|entro\s+|per\s+|截止\s*|截至\s*|by\s+)?"
    rf"(?P<bold>\*\*)?{_PERIOD}(?(bold)\*\*)", re.I,
)
_ADVICE = re.compile(r"建议|实施时长|试点|\b(?:recommend\w*|action plan|pilot|raccomand\w*|pilota)\b", re.I)
_SENTENCES = re.compile(r"[^\n。！？!?；;]+?(?:[。！？!?；;]|\.(?=\s|$)|(?=\n|$))|[\n。！？!?；;]")
_CLAUSES = re.compile(r"[，；;]|,(?!\d)|(?<!\d),")
_NUMBER = r"\d+(?:,\d{3})*(?:\.\d+)?"
_COUNT = re.compile(rf"(?P<n>{_NUMBER})\s*\**\s*(?P<unit>趟|批|笔|条|项|箱|件|卷|次|个|人|记录|行|"
                    r"(?:trips?|rows?|records?|items?|units?|cases?|lotti|righe|viaggi)\b)", re.I)
_SHARE = re.compile(r"(?:占(?!用)|占比|\bshare\b|\bof the total\b|\bdel totale\b|\bquota\b)", re.I)
_PERCENT = re.compile(r"(?P<n>\d+(?:[.,]\d+)?)\s*[%％]")
_GROUP_NAMES = r"车间|产线|班组|门店|区域|品类|客户|供应商|机台|工段|workshop|plant|group|store|region|reparto"
_GROUP_COLUMN = re.compile(_GROUP_NAMES, re.I)
_GROUP_MENTION = re.compile(
    rf"^\s*(?:在|其中)?\s*\**\s*(?P<label>[\w.-]{{1,40}}?)\s*\**\s*(?P<kind>{_GROUP_NAMES})", re.I,
)
_LIST_GROUP = re.compile(rf"^\s*[-•]\s*\**\s*(?P<label>[\w.-]+)\s*\**\s*[:：]\s*\**\s*(?P<n>{_NUMBER})")
_SHARE_NUMBER = re.compile(r"(?P<n>\d+(?:[.,]\d+)?(?:\s*/\s*\d+)?\s*[%％]?)")
_QUOTED = re.compile(r"[「『“‘\"`][^」』”’\"`\n]+[」』”’\"`]")
_USER_RANGE = re.compile(
    r"\d+(?:[.,]\d+)?\s*(?:℃|°[CF]|摄氏度|度|%)?\s*(?:到|至|~|～|[-–—]|\bto\b|\ba\b)\s*"
    r"\d+(?:[.,]\d+)?\s*(?:℃|°[CF]|摄氏度|度|%|分钟|小时|minutes|ore|minuti)", re.I,
)
_AGGREGATE = re.compile(r"(?:合计|总计|共计|一共|总共|小计|共|累计|\b(?:total(?:led|ed)?|subtotal|in tutto|totale)\b)", re.I)
_EXPLICIT_COUNT_TOTAL = re.compile(r"^\s*\**\s*(?:共有|共计|一共|总计|\btotal\s*[:=]|\bin tutto\b)\s*\**", re.I)
_ROLLUP = re.compile(rf"(?P<n>{_NUMBER})\s*\**\s*(?P<unit>kg|公斤|吨|分钟|小时|元|欧元|"
                     r"(?:minutes?|hours?|euros?|tonnes?|chilogrammi|minuti|ore)\b)", re.I)
_TEXT = {
    "zh-CN": ("源表没有该指标的阈值，以上只描述范围与极值。",
              "分组数量、占比或合计已按源表核对更正。",
              "源表缺少可绘制所问指标的数据，本次未出图。", "作业人数"),
    "en-US": ("The source has no threshold for this metric. The answer describes only its range and extremes.",
              "Group counts, shares, or totals were corrected using the source.",
              "The requested metric cannot be charted from the available source columns.", "staff count"),
    "it-IT": ("La fonte non indica soglie per questa metrica. La risposta descrive solo l'intervallo e gli estremi.",
              "I conteggi, le quote o i totali sono stati corretti in base alla fonte.",
              "Le colonne disponibili non consentono di tracciare la metrica richiesta.", "numero di addetti"),
}


_MISSING_VALUES = {"", "-", "—", "n/a", "nan", "none", "null", "tbd", "无", "未知", "未设置", "未提供",
                   "未设定", "无数据", "不适用", "unknown", "ignoto"}


def _source_values(frame: pd.DataFrame, pattern: re.Pattern):
    for name, series in frame.items():
        if pattern.search(str(name).replace("_", " ")):
            values = series.dropna().astype(str).str.strip().str.casefold()
            yield str(name), values[~values.isin(_MISSING_VALUES)]


def _has_threshold(fields: list[str], text: str) -> bool:
    families = {family for family in _MEASUREMENT_FAMILIES if family.search(text)}
    linked = [{family for family in _MEASUREMENT_FAMILIES if family.search(name.replace("_", " "))}
              for name in fields]
    return bool(linked) and (not families or any(not item for item in linked) or families <= set().union(*linked))


def _strip_judgment(sentence: str, locale: str) -> str:
    """Keep measurements in mixed clauses and remove evaluative fragments."""
    sentence = re.sub(r"[（(][^（）()\d]*[）)]", lambda match: "" if _JUDGMENT.search(match[0]) else match[0], sentence)
    kept = []
    for clause in _CLAUSES.split(sentence):
        judgment = _JUDGMENT.search(clause)
        if not judgment or _NO_BASIS.search(clause):
            kept.append(clause)
            continue
        before = clause[:judgment.start()]
        if re.search(r"\d", before):
            kept.append(re.sub(r"\s*[（(]\s*(?:可能为|属于|是|is|may be|è)?\s*$", "", before).rstrip())
        elif re.search(r"\d", clause):
            kept.append(_JUDGMENT.sub("", clause).strip())
    text = ("，" if locale == "zh-CN" else ",").join(part for part in kept if part.strip()).rstrip()
    if text and sentence[-1] in "。.!！?？" and text[-1] not in "。.!！?？":
        text += sentence[-1]
    return text


def _source_references(text: str, names: set[str], values: set[str], query: str) -> tuple[str, dict]:
    """Protect literal field names, reported statuses, and quoted question terms."""
    protected = {}
    quoted_terms = {m[0][1:-1] for m in _QUOTED.finditer(query)}

    def save(value: str) -> str:
        marker = chr(0xE000 + len(protected))
        protected[marker] = value
        return marker

    text = _QUOTED.sub(lambda m: save(m[0]) if m[0][1:-1].casefold() in values
                       or m[0][1:-1] in names or m[0][1:-1] in quoted_terms else m[0], text)
    for name in sorted(names, key=len, reverse=True):
        if _JUDGMENT.search(name) and not _JUDGMENT.fullmatch(name) and name in text:
            text = text.replace(name, save(name))
    if re.search(r"状态|取值|列值|标记为|\b(?:status|value|stato|valore)\b", text, re.I):
        text = _JUDGMENT.sub(lambda m: save(m[0]) if m[0].casefold() in values else m[0], text)
    return text, protected


def _number(match: re.Match) -> Decimal:
    return Decimal(match["n"].replace(",", "." if match.re is _PERCENT else ""))


def _matches(value, claim: re.Match) -> bool:
    if value is None or not math.isfinite(float(value)):
        return False
    number = _number(claim)
    precision = Decimal(1).scaleb(number.as_tuple().exponent)
    return abs(Decimal(str(value)) - number) <= precision / 2


def _unit_matches(unit: str, measure: str) -> bool:
    for aliases in (("kg", "公斤", "千克", "chilogrammi"), ("分钟", "minuti", "min", "minutes"),
                    ("小时", "hours", "ore"), ("趟", "trips", "viaggi"), ("件", "units", "items")):
        if unit.casefold() in aliases:
            return any(alias in measure.casefold() for alias in aliases)
    return unit.casefold() in measure.casefold()


def group_claim_present(answer: str) -> bool:
    return any(_LIST_GROUP.match(line) or (line.lstrip().startswith("|") and re.search(r"\|\s*\**\d", line))
               or (_GROUP_COLUMN.search(line) and (_COUNT.search(line) or _SHARE.search(line) or _ROLLUP.search(line)))
               for line in answer.splitlines())


def _row_counts(series: pd.Series) -> dict:
    return series.dropna().astype(str).str.strip().str.casefold().value_counts().to_dict()


def _numeric_rendering(value, literal: str, *, share: bool) -> str | None:
    """Return a replacement only when the displayed precision disagrees with the source."""
    raw = literal.strip()
    suffix = raw[-1:] if raw.endswith(("%", "％")) else ""
    if "/" in raw:
        if not share or suffix:
            return None
        try:
            actual = Fraction(raw.replace(" ", ""))
        except (ValueError, ZeroDivisionError):
            return None
        expected = Fraction(value).limit_denominator()
        return f"{expected.numerator}/{expected.denominator}" if expected != actual else None
    number = raw.removesuffix(suffix) if suffix else raw
    decimal_comma = share and "," in number and "." not in number
    parsed = Decimal(number.replace(",", "." if decimal_comma else ""))
    expected = Decimal(str(value)) * (100 if suffix else 1)
    precision = max(0, -parsed.as_tuple().exponent)
    if share and not suffix and precision == 0:
        precision = 2
    if abs(expected - parsed) <= Decimal(1).scaleb(-precision) / 2:
        return None
    spec = "," if not share and "," in number else ""
    formatted = format(expected, f"{spec}.{precision}f")
    return (formatted.replace(".", ",") if decimal_comma else formatted) + suffix


class _GroupClaimAudit:
    """Use an executed plan, or a provable whole-table row count for a named dimension."""

    def __init__(self, frame, result, query, full_source):
        self.result = result
        self.frame = frame if full_source and result is None and not re.search(
            r"\d+\s*月|\d{4}-\d|上周|本周|本月|上月|昨天|今天|缺失|未登记|未写|没写|未填", query,
        ) else None
        self.metric = None
        if result and result.verification_scope is not None:
            self.frame, self.metric = result.verification_scope
        self.counts = {}
        self.planned = {}
        self.table = None
        if result and result.mode == "grouped" and len(result.group_by) == 1:
            for row in result.rows:
                self.planned[str(row[0]).strip().casefold()] = row[1:]

    def facts(self, label: str, kind: str | None):
        label = label.strip().casefold()
        result = self.result
        if label in self.planned:
            if kind and kind.casefold() not in result.group_by[0].casefold():
                return []
            return [(result.metric_functions.get(col), result.total_columns.get(col, col) or col, value,
                     result.totals.get(col)) for col, value in zip(result.columns[1:], self.planned[label])
                    if value is not None and math.isfinite(float(value))]
        if self.frame is None:
            return []
        columns = [i for i, name in enumerate(self.frame.columns) if _GROUP_COLUMN.search(str(name))
                   and (not kind or kind.casefold() in str(name).casefold())]
        if len(columns) != 1:
            return []
        index = columns[0]
        grouping = self.frame.iloc[:, index]
        function, measure, total = "count", "", len(self.frame)
        if self.metric:
            function = self.metric["func"]
            measure = self.metric["col"] or self.metric["name"]
            total = result.rows[0][0]
        if index not in self.counts:
            if function == "sum":
                keys = grouping.dropna().astype(str).str.strip().str.casefold()
                self.counts[index] = _to_num(self.frame[measure]).groupby(keys).sum(min_count=1).to_dict()
            elif self.metric and self.metric["col"]:
                self.counts[index] = _row_counts(grouping[self.frame[measure].notna()])
            else:
                self.counts[index] = _row_counts(grouping)
        value = self.counts[index].get(label)
        return [(function, measure, value, total)] if value is not None and math.isfinite(float(value)) else []

    @staticmethod
    def _replace_claim(text, span, facts, *, share=False, unit="", count_only=False):
        values = set()
        for function, measure, value, total in facts:
            if function == "ratio" and share:
                values.add(float(value))
            elif ((function == "count" and (not unit or _COUNT.fullmatch(f"1 {unit}")))
                  or (function == "sum" and not count_only and (not unit or _unit_matches(unit, measure)))):
                if not share:
                    values.add(float(value))
                elif total and 0 <= value <= total:
                    values.add(float(value / total))
        if len(values) != 1:
            return None
        return _numeric_rendering(next(iter(values)), text[slice(*span)], share=share)

    def rewrite(self, sentence: str) -> str:
        # Ignore markup without shifting offsets used to replace the number.
        plain = sentence.replace("*", " ")
        edits = []

        def check(span, facts, **kwargs):
            replacement = self._replace_claim(sentence, span, facts, **kwargs)
            if replacement is not None:
                edits.append((span, replacement))
            return replacement is not None

        if plain.lstrip().startswith("|"):
            cells = list(re.finditer(r"(?<=\|)[^|]+(?=\|)", plain))
            if cells and (kind := _GROUP_COLUMN.fullmatch(cells[0][0].strip())):
                self.table = (kind[0], {i: bool(_SHARE.search(cell[0])) for i, cell in enumerate(cells[1:], 1)
                                        if _SHARE.search(cell[0]) or re.search(r"数量|计数|趟次|记录数|count", cell[0], re.I)})
            elif cells:
                kind, roles = self.table or (None, {1: False, 2: True}
                                             if len(cells) == 3 and re.search(r"[%％/]", cells[2][0]) else {})
                facts = self.facts(cells[0][0], kind) if roles and not re.fullmatch(r"\s*[:-]+\s*", cells[0][0]) else []
                for i, share in roles.items():
                    if i >= len(cells) or not facts:
                        continue
                    cell = cells[i]
                    claim = cell[0].strip()
                    pattern = _SHARE_NUMBER if share else re.compile(_NUMBER)
                    if pattern.fullmatch(claim):
                        start = cell.start() + len(cell[0]) - len(cell[0].lstrip())
                        check((start, start + len(claim)), facts, share=share, count_only=True)
        elif item := _LIST_GROUP.match(sentence):
            facts = self.facts(item["label"], None)
            if sentence[item.end():].lstrip().startswith(("%", "％", "/")):
                if claim := _SHARE_NUMBER.match(plain, item.start("n")):
                    check((claim.start(), claim.start() + len(claim[0].rstrip())), facts, share=True, count_only=True)
            else:
                check(item.span("n"), facts, count_only=True)
                for claim in _PERCENT.finditer(plain, item.end()):
                    check(claim.span(), facts, share=True, count_only=True)
        elif _GROUP_COLUMN.search(plain):
            # Reset at every named group. Bare share clauses inherit only the
            # immediately preceding named group within this sentence.
            offset = 0
            facts = []
            for clause in re.split(r"([，；;]|,(?!\d)|(?<!\d),)", plain):
                if group := _GROUP_MENTION.match(clause):
                    facts = self.facts(group["label"], group["kind"])
                    if self.result and self.result.breakdown_values:
                        column, total, details = self.result.breakdown_values
                        values = [value for label, value, _ in details if value is not None and str(label) in clause]
                        if values and (len(values) == 1 or _AGGREGATE.search(clause)):
                            facts = [(self.result.metric_functions[column], self.result.total_columns.get(column, column),
                                      sum(values), total)]
                elif re.match(r"\s*(?:全月|全表|整月|全部|总计|overall\b|in totale\b)", clause, re.I):
                    facts = []
                if facts:
                    markers = list(_SHARE.finditer(clause))
                    count_part = clause[:markers[0].start()] if markers else clause
                    count_changed = False
                    for pattern in (_COUNT, _ROLLUP):
                        for claim in pattern.finditer(count_part):
                            span = (offset + claim.start("n"), offset + claim.end("n"))
                            count_changed |= check(span, facts, unit=claim["unit"])
                    if count_changed and (increment := re.search(r"另有(?=\s*\d)", count_part)):
                        edits.append(((offset + increment.start(), offset + increment.end()), "共"))
                    for i, marker in enumerate(markers):
                        limit = markers[i + 1].start() if i + 1 < len(markers) else len(clause)
                        tail = clause[marker.end():limit]
                        percentage = list(_PERCENT.finditer(tail)) or list(_SHARE_NUMBER.finditer(tail))[-1:]
                        for claim in percentage:
                            end = claim.start() + len(claim[0].rstrip())
                            check((offset + marker.end() + claim.start("n"), offset + marker.end() + end), facts, share=True)
                offset += len(clause)
        for (start, end), value in sorted(edits, reverse=True):
            sentence = sentence[:start] + value + sentence[end:]
        return sentence


def _correct_explicit_count_total(sentence: str, result: ExecResult | None, query: str) -> str:
    if result is None or not _EXPLICIT_COUNT_TOTAL.match(sentence):
        return sentence
    counts = [column for column, func in result.metric_functions.items() if func == "count"]
    if len(counts) != 1:
        return sentence
    column = counts[0]
    total = result.totals.get(column)
    if total is None and result.mode == "aggregate" and result.rows:
        total = result.rows[0][result.columns.index(column)]
    claim = _COUNT.search(sentence)
    if total is None or claim is None or not _unit_matches(claim["unit"], f"{column} {query}") or _matches(total, claim):
        return sentence
    start, end = claim.span("n")
    return f"{sentence[:start]}{int(total)}{sentence[end:]}"


def _rewrite_deadlines(text: str, deadlines: set[str], day_deadlines: set[str], locale: str, *,
                       deadline_section: bool = False) -> str:
    original = text
    def supported(period: str) -> bool:
        period = period.casefold().strip()
        day_count = re.fullmatch(r"(\d+)\s*(?:天(?:内|试点)?|days?(?: pilot)?|giorni(?: pilota)?)", period)
        return period in deadlines or bool(day_count and day_count[1] in day_deadlines)

    labelled_spans = []

    def labelled(m: re.Match) -> str:
        if supported(m["period"]):
            labelled_spans.append(m[0])
            return m[0]
        return ""

    text = _LABELLED_DEADLINE.sub(labelled, text)

    def inline(m: re.Match) -> str:
        period = m["period"].casefold()
        intro = (m["intro"] or "").strip().casefold()
        timing = (deadline_section or intro not in {"", "在"} or period.endswith(("内", "试点", "pilot", "pilota"))
                  or re.fullmatch(r"下(?:周|月|季度)|立即|immediately|subito", period))
        if not timing or supported(period):
            return m[0]
        if locale == "zh-CN":
            if period.endswith("试点") and intro == "实施":
                return "试点由工厂按实际安排"
            return "按实际安排"
        return {"en-US": "as scheduled by the factory", "it-IT": "secondo il programma dello stabilimento"}[locale]

    if labelled_spans:
        # Keep explicit source-backed deadline labels intact during the inline pass.
        for index, span in enumerate(labelled_spans):
            text = text.replace(span, chr(0xF000 + index), 1)
    text = _INLINE_DEADLINE.sub(inline, text)
    for index, span in enumerate(labelled_spans):
        text = text.replace(chr(0xF000 + index), span)
    if text != original and re.fullmatch(r"\s*[-•]?\s*[：:。.!；;，,]?\s*", text):
        return ""
    return text


def reconcile_free_answer(answer: str, frame: pd.DataFrame, locale: str, *,
                          query: str = "", result: ExecResult | None = None,
                          missing_chart: bool = False, full_source: bool = False) -> tuple[str, bool]:
    threshold_note, group_note, chart_note, staff = _TEXT[locale]
    threshold_fields = [name for name, values in _source_values(frame, _THRESHOLD_FIELD) if not values.empty]
    factory = any(_FACTORY.search(str(name).replace("_", " ")) for name in frame)
    use_staff_term = factory and not any(_TRAFFIC.search(str(name)) for name in frame)
    deadline_values = list(_source_values(frame, _DEADLINE_FIELD))
    deadlines = {value for _, values in deadline_values for value in values.unique()}
    day_deadlines = {value.removesuffix(".0") for name, values in deadline_values
                     if re.search(r"天数|days|giorni", name, re.I) for value in values.unique()}
    names = set(map(str, frame.columns))
    status_values = {value for _, values in _source_values(frame, re.compile(r"状态|结果|判定|status|stato|result", re.I))
                     for value in values.unique() if _JUDGMENT.fullmatch(value)}
    for quote in _QUOTED.finditer(answer):
        value = quote[0][1:-1]
        if value.casefold() not in status_values and _JUDGMENT.fullmatch(value):
            if any(series.eq(value).any() for _, series in frame.items()):
                status_values.add(value.casefold())
    assessment = _QUOTED.sub("", query)
    assessment, _ = _source_references(assessment, names, status_values, "")
    supplied_range = bool(_USER_RANGE.search(assessment))
    range_families = set()
    for part in _CLAUSES.split(assessment):
        if _USER_RANGE.search(part):
            range_families.update(family for family in _MEASUREMENT_FAMILIES if family.search(part))
            if re.search(r"℃|°[CF]|摄氏度", part, re.I):
                range_families.add(_MEASUREMENT_FAMILIES[0])

    def range_covers(text: str) -> bool:
        return supplied_range and (not range_families or all(
            not family.search(text) or family in range_families for family in _MEASUREMENT_FAMILIES))
    audit = _GroupClaimAudit(frame, result, query, full_source) if group_claim_present(answer) else None
    parts = []
    removed_judgment = corrected_group = corrected_total = in_advice = deadline_section = False
    for line in answer.splitlines(keepends=True):
        if line.lstrip().startswith("#"):
            deadline_section = bool(re.search(_DEADLINE_LABEL, line, re.I))
            in_advice = deadline_section or bool(_ADVICE.search(line))
        if in_advice or _ADVICE.search(line) or re.search(_DEADLINE_LABEL, line, re.I):
            line = _rewrite_deadlines(line, deadlines, day_deadlines, locale, deadline_section=deadline_section)
        if use_staff_term:
            line = _TRAFFIC.sub(staff, line)
        if audit and not line.lstrip().startswith("|"):
            audit.table = None
        for sentence in _SENTENCES.findall(line):
            corrected = _correct_explicit_count_total(sentence, result, query)
            corrected_total |= corrected != sentence
            sentence = corrected
            if audit is not None:
                checked = audit.rewrite(sentence)
                corrected_group |= checked != sentence
                sentence = checked
            masked, refs = _source_references(sentence, names, status_values, query)
            metric_text = masked if any(f.search(masked) for f in _MEASUREMENT_FAMILIES) else assessment
            if (not range_covers(metric_text) and _JUDGMENT.search(masked) and not _NO_BASIS.search(masked)
                    and not _has_threshold(threshold_fields, metric_text)):
                if in_advice:
                    masked = masked.replace("异常值", "极值")
                else:
                    masked = _strip_judgment(masked, locale)
                for marker, original in refs.items():
                    masked = masked.replace(marker, original)
                removed_judgment |= masked != sentence
                sentence = masked
            parts.append(sentence)
    cleaned = "".join(parts)
    if removed_judgment:
        cleaned = re.sub(r"(?m)^#{1,6}[^\n]*\n(?:[ \t]*\n)*(?=^#{1,6}\s|\Z)", "", cleaned)
    requested_without_basis = (_ASSESSMENT_QUESTION.search(assessment) and not range_covers(assessment)
                               and not _has_threshold(threshold_fields, assessment))
    if (removed_judgment or requested_without_basis) and threshold_note not in cleaned:
        cleaned = f"{cleaned.rstrip()}\n\n{threshold_note}".lstrip()
    if corrected_group:
        cleaned = append_program_correction(cleaned, group_note, locale)
    elif corrected_total:
        notice = {"zh-CN": "合计已按源表重新计算。", "en-US": "The total was recalculated from the source.",
                  "it-IT": "Il totale è stato ricalcolato usando i dati della fonte."}[locale]
        cleaned = append_program_correction(cleaned, notice, locale)
    if missing_chart:
        cleaned = f"{cleaned.rstrip()}\n\n{chart_note}".lstrip()
    return cleaned, cleaned != answer
