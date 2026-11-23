"""Verify free-form general-analysis answers against the selected source."""
from __future__ import annotations

import math
import re
from decimal import Decimal

import pandas as pd

from smartbi.services.row_level_qa import ExecResult, append_program_correction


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
    r"(?:(?:处于|保持在|均在|在|未超出|超出)(?:合理|正常|标准)范围(?:内|外)?|"
    r"未见明显异常波动|未见明显异常|不?符合(?:工艺)?标准|"
    r"(?:均|都)?(?:无异常|正常|异常值|异常|未达标|达标|未超标|超标|不?合格)(?!率|品|件数|批次|人数|记录)|"
    r"\b(?:within|outside|in) (?:the )?(?:normal|acceptable|specified|expected) (?:range|limits?)\b|"
    r"\b(?:no (?:significant )?(?:anomal(?:y|ies)|abnormalities)|abnormal|normal|anomalous|"
    r"(?:meets?|misses?|exceeds?|below|above) (?:the )?(?:target|standard|limit)|"
    r"(?:within|out of) spec(?:ification)?|compliant|noncompliant)\b|"
    r"\b(?:rientr\w+ nella norma|fuori norma|nei limiti|fuori (?:dai )?limiti|"
    r"(?:nessun[ae]? )?anomal(?:o|a|i|e|ia|ie)|normal[ei]|regolar[ei]|(?:non )?conform[ei]|nella norma|fuori specifica|"
    r"(?:supera|raggiunge) (?:la soglia|il limite|l'obiettivo))\b)", re.I,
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
_DEADLINE = re.compile(
    r"(?:[，,：:]\s*)?(?P<prefix>(?:实施时长|实施期限|期限|时间窗口|试点时长|duration|deadline|durata)\s*[:：]?\s*)?"
    r"\**\s*(?P<intro>(?:实施|为期|在|within|for|entro|per|截止|截至|by)\s*)?\**\s*"
    r"(?P<period>(?P<n>\d+)\s*[-–]?\s*(?:个?工作日|天|周|个?月|days?|weeks?|months?|giorni|settimane|mesi)"
    r"(?P<suffix>\s*(?:内|试点|pilot|pilota))?|\d{4}-\d{2}-\d{2}|(?:本|下)(?:周|月|季度)内?|by (?:next|this) (?:week|month|quarter)|"
    r"entro (?:la prossima settimana|il prossimo mese))\s*\**", re.I,
)
_ADVICE = re.compile(r"行动建议|实施时长|试点|\b(?:recommendations?|action plan|pilot|raccomandazioni|pilota)\b", re.I)
_SENTENCES = re.compile(r"[^\n。！？!?；;]+?(?:[。！？!?；;]|\.(?=\s|$)|(?=\n|$))|[\n。！？!?；;]")
_CLAUSES = re.compile(r"[，；;]|,(?!\d)|(?<!\d),")
_NUMBER = r"\d+(?:,\d{3})*(?:\.\d+)?"
_COUNT = re.compile(rf"(?P<n>{_NUMBER})\s*\**\s*(?P<unit>趟|批|笔|条|项|箱|件|卷|次|个|人|记录|行|"
                    r"(?:trips?|rows?|records?|items?|units?|cases?|lotti|righe|viaggi)\b)", re.I)
_SHARE = re.compile(r"(?:占(?!用)|占比|\bshare\b|\bof the total\b|\bdel totale\b|\bquota\b)", re.I)
_PERCENT = re.compile(r"(?P<n>\d+(?:[.,]\d+)?)\s*[%％]")
_SCOPED = re.compile(
    r"(?:在|其中|^\s*[-•]?\s*)\s*[^，。\n]{1,28}?(?:车间|产线|班组|门店|区域|品类|客户|供应商)|"
    r"\b(?:in (?:the )?|for |nel(?:la)? )[^,.;\n]{1,28}?(?:workshop|plant|group|store|region|reparto)\b", re.I,
)
_AGGREGATE = re.compile(r"(?:合计|总计|共计|一共|总共|小计|共|累计|\b(?:total(?:led|ed)?|subtotal|in tutto|totale)\b)", re.I)
_EXPLICIT_COUNT_TOTAL = re.compile(r"^\s*\**\s*(?:共有|共计|一共|总计|\btotal\s*[:=]|\bin tutto\b)\s*\**", re.I)
_ROLLUP = re.compile(rf"(?P<n>{_NUMBER})\s*\**\s*(?P<unit>kg|公斤|吨|分钟|小时|元|欧元|"
                     r"(?:minutes?|hours?|euros?|tonnes?|chilogrammi|minuti|ore)\b)", re.I)
_TEXT = {
    "zh-CN": ("源表未提供判定阈值、标准或目标，无法判定是否符合要求。",
              "分组数量、占比或合计缺少同口径的源表计算依据，已移除相关表述。",
              "源表缺少可绘制所问指标的数据，本次未出图。", "作业人数"),
    "en-US": ("The source provides no threshold, standard, or target for this assessment.",
              "Group counts, shares, or totals without matching source calculations were removed.",
              "The requested metric cannot be charted from the available source columns.", "staff count"),
    "it-IT": ("La fonte non fornisce soglie, standard o obiettivi per questa valutazione.",
              "Sono stati rimossi i conteggi, le quote o i totali senza riscontro nei calcoli della fonte.",
              "Le colonne disponibili non consentono di tracciare la metrica richiesta.", "numero di addetti"),
}


def _fields_with_values(frame: pd.DataFrame, pattern: re.Pattern) -> list[str]:
    return [column for column in frame if pattern.search(str(column).replace("_", " "))
            and (~frame[column].dropna().astype(str).str.strip().str.lower().isin(
                {"", "-", "—", "n/a", "nan", "none", "无", "未设置"})).any()]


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


def _number(match: re.Match) -> Decimal:
    return Decimal(match["n"].replace(",", "." if match.re is _PERCENT else ""))


def _matches(value, claim: re.Match) -> bool:
    if value is None or not math.isfinite(float(value)):
        return False
    number = _number(claim)
    precision = Decimal(1).scaleb(number.as_tuple().exponent)
    return abs(Decimal(str(value)) - number) <= precision / 2


def _names_in_text(label, text: str) -> bool:
    name = str(label)
    return bool(re.search(rf"(?<![A-Za-z0-9_.-]){re.escape(name)}(?![A-Za-z0-9_.-])", text, re.I)) if name else False


def _unit_matches(unit: str, measure: str) -> bool:
    for aliases in (("kg", "公斤", "千克", "chilogrammi"), ("分钟", "minuti", "min", "minutes"),
                    ("小时", "hours", "ore"), ("趟", "trips", "viaggi"), ("件", "units", "items")):
        if unit.casefold() in aliases:
            return any(alias in measure.casefold() for alias in aliases)
    return unit.casefold() in measure.casefold()


def _supports_claims(result: ExecResult, column: str, value, total, count, rollup, share) -> bool:
    if value is None or not math.isfinite(float(value)):
        return False
    func = result.metric_functions.get(column)
    measure = str(result.total_columns.get(column, column))
    if func == "count":
        if rollup or value > result.matched_rows:
            return False
    elif func == "sum":
        if any(claim and not _unit_matches(claim["unit"], measure) for claim in (count, rollup)):
            return False
    elif func == "ratio":
        return not (count or rollup) and share is not None and _matches(value * 100, share)
    else:
        return False
    return (all(not claim or _matches(value, claim) for claim in (count, rollup))
            and (not share or (total and 0 <= value <= total and _matches(value / total * 100, share))))


def _unsupported_group_sentence(sentence: str, result: ExecResult | None) -> bool:
    plain = sentence.replace("*", "")
    count = _COUNT.search(plain)
    share = _PERCENT.search(plain) if _SHARE.search(plain) else None
    rollup = _ROLLUP.search(plain) if _AGGREGATE.search(plain) else None
    if not any((count, share, rollup)):
        return False
    # The existing total reconciliation resolves whole-table versus local scope for additive measures.
    if result and result.asks_total and not share and "count" not in result.metric_functions.values():
        return False

    group_count = len(result.group_by) if result and result.mode == "grouped" else 0
    matching_rows = [row for row in result.rows if all(_names_in_text(label, plain) for label in row[:group_count])
                     ] if group_count else []
    breakdown = result.breakdown_values if result else None
    matched_reasons = [value for label, value, _ in breakdown[2]
                       if value is not None and _names_in_text(label, plain)] if breakdown else []
    if not matching_rows and not matched_reasons and not _SCOPED.search(plain):
        return False
    if not result:
        return True

    if matched_reasons and (len(matched_reasons) == 1 or _AGGREGATE.search(plain)):
        column, total, _ = breakdown
        if _supports_claims(result, column, sum(matched_reasons), total, count, rollup, share):
            return False
    for row in matching_rows:
        for column, value in zip(result.columns[group_count:], row[group_count:]):
            if _supports_claims(result, column, value, result.totals.get(column), count, rollup, share):
                return False
    # Descriptive row counts without aggregation language can be ordinary observations.
    return bool(share or rollup or (count and (_AGGREGATE.search(plain) or _SCOPED.search(plain))))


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


def reconcile_free_answer(answer: str, frame: pd.DataFrame, locale: str, *,
                          query: str = "", result: ExecResult | None = None,
                          missing_chart: bool = False) -> tuple[str, bool]:
    threshold_note, group_note, chart_note, staff = _TEXT[locale]
    threshold_fields = _fields_with_values(frame, _THRESHOLD_FIELD)
    factory = any(_FACTORY.search(str(name).replace("_", " ")) for name in frame)
    deadline_fields = _fields_with_values(frame, _DEADLINE_FIELD)
    deadlines = {str(value).strip().casefold() for name in deadline_fields for value in frame[name].dropna()}
    parts = []
    removed_judgment = removed_group = corrected_total = in_advice = False

    def strip_deadline(match: re.Match) -> str:
        period = match["period"].casefold()
        if (match["n"] or re.fullmatch(r"\d{4}-\d{2}-\d{2}|[本下](?:周|月|季度)", period)) and not any(
            match[tag] for tag in ("prefix", "intro", "suffix")
        ):
            return match[0]  # calendar labels and observed periods
        day_count = re.fullmatch(r"(\d+)\s*(?:天(?:试点)?|days?(?: pilot)?|giorni(?: pilota)?)", period)
        return match[0] if period in deadlines or (day_count and day_count[1] in day_deadlines) else ""

    day_deadlines = {str(value).removesuffix(".0") for name in deadline_fields
                     if re.search(r"天数|days|giorni", str(name), re.I) for value in frame[name].dropna()}
    for sentence in _SENTENCES.findall(answer):
        # A scoped qualification after a comma can follow a correct main count.
        # Keep the main count even when its subsequent breakdown cannot be verified.
        scope = _SCOPED.search(sentence)
        split = scope.start() if scope and _CLAUSES.search(sentence[:scope.start()]) else 0
        intro, claim = sentence[:split], sentence[split:]
        if _unsupported_group_sentence(claim, result):
            removed_group = True
            parts.append(intro.rstrip(" ，,") + ("。" if intro and locale == "zh-CN" else "." if intro else ""))
            continue
        corrected = _correct_explicit_count_total(sentence, result, query)
        corrected_total |= corrected != sentence
        sentence = corrected
        if _JUDGMENT.search(sentence) and not _NO_BASIS.search(sentence) and not _has_threshold(
            threshold_fields, sentence if any(family.search(sentence) for family in _MEASUREMENT_FAMILIES) else query,
        ):
            sentence = _strip_judgment(sentence, locale)
            removed_judgment = True
        if factory:
            sentence = _TRAFFIC.sub(staff, sentence)
        if in_advice or _ADVICE.search(sentence):
            sentence = _DEADLINE.sub(strip_deadline, sentence)
        if sentence.lstrip().startswith("#"):
            in_advice = bool(_ADVICE.search(sentence))
        parts.append(sentence)

    cleaned = "".join(parts)
    if removed_judgment or removed_group:
        cleaned = re.sub(r"(?m)^#{1,6}[^\n]*\n(?:[ \t]*\n)*(?=^#{1,6}\s|\Z)", "", cleaned)
    requested_without_basis = _ASSESSMENT_QUESTION.search(query) and not _has_threshold(threshold_fields, query)
    if (removed_judgment or requested_without_basis) and not _NO_BASIS.search(cleaned):
        cleaned = f"{cleaned.rstrip()}\n\n{threshold_note}".lstrip()
    if removed_group:
        cleaned = append_program_correction(cleaned, group_note, locale)
    elif corrected_total:
        notice = {"zh-CN": "合计已按源表重新计算。", "en-US": "The total was recalculated from the source.",
                  "it-IT": "Il totale è stato ricalcolato usando i dati della fonte."}[locale]
        cleaned = append_program_correction(cleaned, notice, locale)
    if missing_chart:
        cleaned = f"{cleaned.rstrip()}\n\n{chart_note}".lstrip()
    return cleaned, cleaned != answer
