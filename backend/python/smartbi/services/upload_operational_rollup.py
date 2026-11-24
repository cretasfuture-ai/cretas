"""Compute operational upload answers before generating prose or choosing charts."""
from __future__ import annotations

import re
from decimal import Decimal
from functools import partial

import pandas as pd

from smartbi.services.answer_blocks import AnswerBlocks, MAX_TABLE_ROWS, _display_label, conclusion
from smartbi.services.general_analysis_grounding import compare_source_thresholds
from smartbi.services.question_chart import bind_measure_chart, combine_bound_chart_axes
from smartbi.services.row_level_qa import (
    PlanError, RowLevelOutcome, _date_column, _metric_base, hash_escaped_column, strip_code_hash,
)
from smartbi.services.upload_daily_ask import (
    _CALENDAR, _COMPLEX_SCOPE, _QUOTED, _ROLLUP_EQUALITY, _ROLLUP_FILTER_PREFIX, _WORDS,
    _chart, _detail_rows, _group_requested, _mentions, _numeric_values, _ratio_formula, _ratio_values,
    _daily_calendar_scope, upload_rollup_refusal,
)


def _patterns(**patterns):
    return {key: re.compile(pattern, re.I) for key, pattern in patterns.items()}


_FIELDS = _patterns(
    missing=r"(?:未写|未填|漏填|缺少|没写|没有).*(?:批号|批次).*(?:趟|次|批|数)|"
            r"(?:批号|批次).*(?:未写|未填|漏填|缺失).*(?:趟|次|批|数)|"
            r"(?:missing|unrecorded|without).*(?:lot|batch)|(?:senza|mancant\w*).*(?:lotto|lotti)|(?:lotto|lotti).*mancant",
    runs=r"趟次|操作次数|批次(?:数)?|\b(?:runs|trips|batches|viaggi|cicli|lotti)\b",
    workshop=r"^(?:车间(?:名称)?|生产区|班组|workshop|department|reparto|squadra)$",
    machine=r"^(?:机台(?:名称|编号)?|机器|设备(?:名称|编号)?|machine|equipment|macchina|impianto)$",
    downtime=r"停机(?:时间|时长|分钟)|\bdowntime\b|\b(?:tempo di fermo|fermo macchina)\b",
    reason=r"停机原因|故障原因|^原因$|\b(?:downtime reason|cause of downtime|motivo del fermo|causa del fermo)\b",
    duration=r"醒发分钟|醒发时长|醒发时间|发酵时间|\b(?:proofing|fermentation) (?:minutes?|time|duration)\b|"
             r"\b(?:tempo|minuti|durata) di (?:lievitazione|fermentazione)\b",
    temperature=r"温度|肉温|\btemperatur[ea]\b",
    humidity=r"湿度|\b(?:humidity|umidità)\b",
    exceptions=r"(?:超温|(?:温度|肉温).*(?:超出|超限|超标|越界)).*(?:趟|次|批|数)|"
               r"(?:out.of.range|over.temperature|temperature excursions).*(?:runs|trips|batches|count)|"
               r"(?:cicli|lotti|conteggio).*temperatura.*fuori (?:limite|intervallo)",
    product=r"^(?:产品(?:名称)?|商品(?:名称)?|product(?: name)?|prodotto|nome prodotto)$",
    product_code=r"产品编码|产品代码|\b(?:sku|product id|product code|codice prodotto)\b",
    output=r"^(?:良品|合格品)(?:产量|重量)?(?:kg|公斤|千克)?$|"
           r"\b(?:good output|good weight|conforming output|prodotti conformi|peso conforme)\b",
    total_output=r"^(?:总产量|总生产量|实产总量|产量)(?:kg|公斤|千克)?$|"
                 r"^(?:total output|production quantity|quantità prodotta|produzione totale)(?: kg)?$",
    yield_rate=r"出成率|良品率|良率|\b(?:yield(?: rate)?|resa)\b",
)
_ASK = _patterns(
    missing=r"(?:未写|未填|没写|漏填|没有|缺失).{0,12}(?:批号|批次)|"
            r"(?:批号|批次).{0,8}(?:未写|未填|漏填|缺失)|"
            r"(?:missing|unrecorded|without).{0,16}(?:lot|batch)|(?:senza|mancant\w*).{0,16}lott[oi]|lott[oi].{0,12}mancant",
    downtime=r"停机|\bdowntime\b|\bfermo\b",
    machine=r"机台|哪台机|设备|\b(?:machines?|equipment|macchin[ae]|impiant[oi])\b",
    assessment=r"异常|是否正常|超(?:限|标)|\b(?:abnormal|anomal\w*|out of (?:range|spec)|within limits|fuori limite)\b",
    duration=r"醒发|发酵|\b(?:proofing|fermentation|lievitazione|fermentazione)\b",
    temperature=r"温湿度|温度|肉温|\btemperatur[ea]\b",
    humidity=r"温湿度|湿度|\b(?:humidity|umidità)\b",
    exceptions=r"超温|超出|超限|超标|越界|\b(?:out of range|over.temperature|excursions?|fuori (?:limite|intervallo))\b",
    product=r"产品|商品|\b(?:products?|prodott[oi])\b",
    output=r"产量|良品|\b(?:output|production|produzione|prodotti conformi)\b",
    group=r"按|各|分组|排行|排名|\b(?:by|per|each|rank\w*|classifica)\b",
)
_COUNT_REQUEST = re.compile(r"多少|几趟|几次|几批|占比|汇总|统计|\b(?:how many|count|total|share|quanti|totale|quota)\b", re.I)
_LIMITS = re.compile(
    r"(?:(?:between|from|tra|fra)\s+)?(?P<lo>[+-]?\d+(?:[.,]\d+)?)\s*(?:℃|°C|°F)?"
    r"\s*(?:到|至|[–~～-]|to|and|a|e)\s*(?P<hi>[+-]?\d+(?:[.,]\d+)?)\s*(?:℃|°C|°F)?", re.I,
)
_UNIT = re.compile(r"℃|°[CF]|摄氏度|%|％|(?<![a-z])(?:kg|min(?:utes?|uti)?|hours?|ore)(?![a-z])|分钟|小时", re.I)
_UNITS = {"摄氏度": "℃", "°c": "℃", "％": "%", "分钟": "min", "minute": "min", "minutes": "min",
          "minuti": "min", "小时": "h", "hour": "h", "hours": "h", "ore": "h"}
_THRESHOLD = re.compile(r"阈值|标准|上限|下限|\b(?:threshold|standard|limit|soglia|limite)\b", re.I)


def _field(frame, question, family, *, exclude=()):
    pattern = _FIELDS[family]
    names = [name for name in frame if name not in exclude
             and (family == "exceptions" or not _THRESHOLD.search(name))
             and (family != "downtime" or not _FIELDS["reason"].search(name))
             and (pattern.search(_metric_base(name).replace("_", " "))
                  or (family != "output" and pattern.search(name.replace("_", " "))))]
    explicit = [name for name in names if _mentions(question, name)]
    candidates = explicit or names
    return candidates[0] if len(candidates) == 1 else None


def _dimensions(frame, meta):
    dimension = {row["original_name"] for row in meta or []
                 if row.get("is_dimension") and row.get("original_name") in frame}
    return dimension | {name for name in frame if any(_FIELDS[role].search(name) for role in
                        ("workshop", "machine", "product", "product_code"))}


def _scope(question, frame, meta, date_col, dates, operation):
    """Consume only calendar scopes and explicit dimension equality."""
    labels = []
    equality = _ROLLUP_EQUALITY.search(question)
    prefix = _ROLLUP_FILTER_PREFIX.match(question)
    condition = None
    if equality:
        condition = [next(value for value in _QUOTED.fullmatch(equality[key]).groups() if value is not None)
                     for key in ("field", "value")]
        question = question[:equality.start()]
    if prefix and not _CALENDAR.search(prefix["condition"]):
        if condition:
            return None
        value = prefix["condition"].strip()
        names = [name for name in _dimensions(frame, meta) if value.casefold().startswith(name.casefold() + " ")]
        if len(names) != 1:
            return None
        condition = [names[0], value[len(names[0]):].strip()]
        question = question[prefix.end():]
    masked = _QUOTED.sub(lambda m: " " * len(m[0]), question)
    bare, calendars, periods, _, bounds = _daily_calendar_scope(masked, question, "none", source_dates=dates)
    scope_text = _QUOTED.sub(" ", bare)
    for name in sorted(frame, key=len, reverse=True):
        if _mentions(scope_text, name):
            scope_text = re.sub(re.escape(name), " ", scope_text, flags=re.I)
    if operation == "exceptions":
        scope_text = _LIMITS.sub(" ", scope_text)
    if _COMPLEX_SCOPE.search(scope_text):
        return None
    if set(next(v for v in m.groups() if v is not None) for m in _QUOTED.finditer(bare)) - set(frame):
        return None
    if periods or bounds:
        if date_col is None or dates.loc[_detail_rows(frame, None)].isna().any():
            return None
        if bounds:
            frame = frame.loc[dates.dt.date.between(*bounds)]
            labels.append(" – ".join(map(str, bounds)))
        else:
            year, month, day = periods[0]
            mask = dates.dt.month.eq(month)
            if day:
                mask &= dates.dt.day.eq(day)
            if year:
                mask &= dates.dt.year.eq(year)
            elif dates[mask].dt.year.nunique() != 1:
                return None
            frame = frame.loc[mask]
            labels.append(calendars[0][0])
    if condition:
        name, value = condition
        if name not in frame or name not in _dimensions(frame, meta):
            return None
        frame = frame.loc[frame[name].astype("string").str.strip().str.casefold().eq(value.casefold())]
        labels.append(f"{name} = {value}")
    return (frame, ", ".join(labels)) if not frame.empty else None


def _pick_operation(question, frame):
    asked = {kind for kind, pattern in _ASK.items() if pattern.search(question)}
    if _FIELDS["yield_rate"].search(question) and "output" in asked and _WORDS["total"].search(question) \
            and not (_WORDS["daily"].search(question) or "group" in asked):
        return "yield"
    if "missing" in asked and _COUNT_REQUEST.search(question) and (
            _field(frame, question, "missing") or _field(frame, question, "workshop")):
        return "missing"
    if {"downtime", "machine"} <= asked and (
            _CALENDAR.search(question) or "group" in asked
    ) and (_WORDS["high"].search(question) or "group" in asked or re.search(
        r"最长|\blongest\b|\bpiù lung[oa]\b", question, re.I
    )) and not re.search(
                r"开机|停机次数|对比|差多少|\b(?:uptime|compare|difference|avviamento|confronto|differenza)\b", question, re.I):
        return "downtime"
    if {"assessment", "duration"} <= asked and asked & {"temperature", "humidity"} and _WORDS["mean"].search(question):
        return "condition"
    if {"temperature", "exceptions", "product"} <= asked and (
        _WORDS["daily"].search(question) or re.search(r"\bdata\b", question, re.I)
    ):
        return "exceptions"
    return None


def _unit(name, default=""):
    match = _UNIT.search(name)
    return _UNITS.get(match[0].lower(), _UNITS.get(match[0], match[0])) if match else default


def _format(value, locale, unit="", precision=2, *, fixed=False):
    text = f"{value:,.{precision}f}"
    if not fixed and precision:
        text = text.rstrip("0").rstrip(".")
    if locale == "it-IT":
        text = text.translate(str.maketrans(",.", ".,"))
    return text + (unit if unit == "%" else f" {unit}" if unit else "")


_COPY = {
    "zh-CN": ("平均", "范围", "源表未提供可用的判定阈值", "超出阈值", "在阈值内", "行", "未记录原因", "日期", "占比"),
    "en-US": ("Average", "Range", "No usable assessment threshold in the source", "Outside limits",
              "Within limits", "rows", "Reason not recorded", "Date", "Share"),
    "it-IT": ("Media", "Intervallo", "Nessuna soglia di valutazione utilizzabile nella fonte", "Fuori limite",
              "Entro i limiti", "righe", "Motivo non registrato", "Data", "Quota"),
}


def _answer(locale, lines, charts, items, scope):
    if scope:
        label = {"zh-CN": "筛选范围", "en-US": "Filters", "it-IT": "Filtri"}[locale]
        note = f"{label}: {_display_label(scope)}"
        lines.append(note)
        items.append({"type": "note", "text": note})
    if not items:
        items = [{"type": "note", "text": lines[0]}]
    blocks = AnswerBlocks.payload(conclusion(lines[0]), items)
    return RowLevelOutcome("computed", answer="\n".join(lines), charts=charts if all(charts) else [], blocks=blocks)


def _table(headers, rows, *, show_chart=False):
    if not rows:
        return None
    if len(rows) < 2:
        context = " · ".join(cell for cell in rows[0] if isinstance(cell, str))
        metrics = []
        for header, cell in zip(headers, rows[0]):
            if isinstance(cell, dict):
                unit = header[2] if len(header) > 2 else ""
                suffix = unit if unit == "%" else f" {unit}" if unit else ""
                metrics.append({"label": header[0], "display": cell["display"] + suffix, "context": context})
        return {"type": "metrics", "items": metrics}
    return {"type": "table", "columns": [AnswerBlocks.column(*header) for header in headers],
            "rows": rows[:MAX_TABLE_ROWS], "rowCount": len(rows),
            "previewRows": 10 if len(rows) > 20 else len(rows),
            "initialView": "chart" if show_chart else "table", "tableCollapsed": False,
            **({"chartRowIndices": list(range(min(len(rows), MAX_TABLE_ROWS)))} if show_chart else {}),
            **({"truncated": True} if len(rows) > MAX_TABLE_ROWS else {})}


def _number(value, locale, *, percent=False):
    return {"value": float(value), "display": _format(value, locale, fixed=percent)}


def _series_chart(kind, metric, unit, values):
    chart = _chart(kind, metric, metric, unit, values)
    if unit:
        suffix = unit if unit == "%" else f" {unit}"
        chart["option"]["yAxis"]["axisLabel"] = {"formatter": "{value}" + suffix}
    return bind_measure_chart(chart, metric)


def _labels(source, field):
    labels = source[field].astype("string").str.strip()
    if labels.isna().any() or labels.eq("").any():
        return None
    return labels.map(strip_code_hash) if hash_escaped_column(labels) else labels


def _group_rollup(source, q, locale, scope, operation, date_col, dates, field_meta):
    metric = _field(source, q, operation)
    group = _field(source, q, {"missing": "workshop", "downtime": "machine", "exceptions": "product"}[operation])
    explicit_groups = {name for name in _dimensions(source, field_meta) if name != date_col and _group_requested(q, name)}
    if operation == "missing" and len(explicit_groups) == 1:
        group = explicit_groups.pop()
    if operation == "exceptions":
        product_code = _field(source, q, "product_code")
        if not group or product_code in explicit_groups:
            group = product_code
    if explicit_groups - {group}:
        return None
    if not metric or not group:
        return None
    labels = _labels(source, group)
    values = _numeric_values(source[metric])
    if labels is None or values.isna().any() or values.lt(0).any():
        return None
    if operation != "downtime" and any(value != value.to_integral_value() for value in values):
        return None
    date_label, share_label = _COPY[locale][-2:]
    if operation == "exceptions":
        limit = _LIMITS.search(q)
        declared = _LIMITS.search(metric)
        limits = lambda match: tuple(Decimal(match[name].replace(",", ".")) for name in ("lo", "hi"))
        if limit and (not declared or limits(limit) != limits(declared)):
            return None
        if date_col is None or dates.loc[source.index].isna().any():
            return None
        days = dates.loc[source.index].dt.strftime("%Y-%m-%d")
        groups = values.groupby([days, labels]).sum()
        positive = groups[groups.gt(0)]
        keys = {f"{day} · {label}": value for (day, label), value in positive.items()}
        rows = [[day, label, _number(value, locale)] for (day, label), value in positive.items()]
        title = f"{metric}: {_format(values.sum(), locale)}"
        charts = [_series_chart("bar", metric, "", keys)] if keys else []
        table = _table([(date_label,), (group,), (metric, "number")], rows)
        return _answer(locale, [title, *(f"{_display_label(key)}: {_format(value, locale)}" for key, value in keys.items())],
                       charts, [table] if table else [], scope)

    groups = values.groupby(labels).sum().sort_values(ascending=False, kind="stable").to_dict()
    total = sum(groups.values())
    unit = _unit(metric, "min" if operation == "downtime" else "")
    charts = [_series_chart("bar", metric, unit, groups)]
    rows = [[label, _number(value, locale)] for label, value in groups.items()]
    headers = [(group,), (metric, "number", unit)]
    titles = [f"{label}: {_format(value, locale, unit)}" for label, value in groups.items()]
    title = f"{metric}: {_format(total, locale, unit)}"
    items = []
    if operation == "missing":
        denominator = _field(source, q, "runs", exclude=(metric,))
        if not denominator:
            return None
        runs = _numeric_values(source[denominator])
        if runs.isna().any() or runs.lt(values).any() or any(run != run.to_integral_value() for run in runs):
            return None
        all_runs = runs.sum()
        totals = runs.groupby(labels).sum()
        headers += [(denominator, "number"), (share_label, "percent", "%")]
        for row, (label, value) in zip(rows, groups.items()):
            group_total = totals[label]
            ratio = 100 * value / group_total if group_total else None
            row.extend([_number(group_total, locale), _number(ratio, locale, percent=True) if ratio is not None else None])
        if all_runs:
            title += f" / {denominator}: {_format(all_runs, locale)} ({_format(100 * total / all_runs, locale, '%', fixed=True)})"
        ranks = {}
        for index, value in enumerate(groups.values(), 1):
            ranks.setdefault(value, index)
        titles = [f"{ranks[value]}. {_display_label(label)}: {_format(value, locale)} / {_format(totals[label], locale)}"
                  + (f" ({_format(100 * value / totals[label], locale, '%', fixed=True)})" if totals[label] else "")
                  for label, value in groups.items()]
    else:
        leaders = [label for label, value in groups.items() if value == max(groups.values())]
        title = f"{metric} · {', '.join(leaders)}: {_format(max(groups.values()), locale, unit)}"
        reason = _field(source, q, "reason")
        if reason:
            reason_label = _COPY[locale][6]
            leading = labels.isin(leaders) & values.gt(0)
            reasons = source.loc[leading, reason].astype("string").str.strip().replace("", pd.NA).fillna(reason_label)
            breakdown = values[leading].groupby([labels[leading], reasons]).sum().sort_values(ascending=False)
            items.append(_table(headers[:1] + [(reason,), headers[1]],
                                [[label, why, _number(value, locale)] for (label, why), value in breakdown.items()]))
            titles += [f"{label} · {why}: {_format(value, locale, unit)}" for (label, why), value in breakdown.items()]
        elif re.search(r"原因|\breason\b|\bcause\b|\bmotivo\b|\bcausa\b", q, re.I):
            titles.append(_COPY[locale][6])
    return _answer(locale, [title, *titles], charts, [item for item in [_table(headers, rows), *items] if item], scope)


def _measurements(source, q, locale, scope, dates):
    duration = _field(source, q, "duration")
    columns = {name: _field(source, q, name) for name in ("temperature", "humidity") if _ASK[name].search(q)}
    if not duration or not columns or not all(columns.values()):
        return None
    fallback_units = {duration: "min", **{field: unit for field, unit in
                       ((columns.get("temperature"), "℃"), (columns.get("humidity"), "%")) if field}}
    mean, span, missing, outside, within, row_label, _, date_label, _ = _COPY[locale]
    lines, charts, items, time_tables = [], [], [], []
    for metric, fallback in fallback_units.items():
        values = _numeric_values(source[metric]).dropna()
        if values.empty:
            return None
        unit = _unit(metric, fallback)
        average, low, high = (_format(value, locale, unit) for value in (values.mean(), values.min(), values.max()))
        lines.append(f"{metric} · {mean}: {average} · {span}: {low} – {high}")
        metrics = [{"label": f"{metric} · {label}", "display": display}
                   for label, display in ((mean, average), (span, f"{low} – {high}"))]
        if metric in columns.values():
            checked = compare_source_thresholds(source, metric, values, q, unit)
            judgment = (f"{metric} · {outside}: {checked[0]} / {checked[1]} {row_label} · "
                        f"{within}: {checked[1] - checked[0]}" if checked else f"{metric} · {missing}")
            lines.append(judgment)
            items.append({"type": "note", "text": judgment})
        items.append({"type": "metrics", "items": metrics})
        if dates is not None and dates.loc[values.index].notna().all():
            daily = values.groupby(dates.loc[values.index].dt.strftime("%Y-%m-%d")).mean().to_dict()
            if len(daily) > 1:
                charts.append(_series_chart("line", metric, unit, daily))
                time_tables.append(_table([(date_label,), (metric, "number", unit)],
                                          [[day, _number(value, locale)] for day, value in daily.items()],
                                          show_chart=True))
    # The existing ask UI attaches one chart to each table. Keep that order.
    if len(charts) == len(fallback_units) and all(charts):
        items.extend(time_tables)
    else:
        charts = []
    return _answer(locale, lines, charts, items, scope)


def _weighted_output(source, q, locale, scope, dates):
    metric = _field(source, q, "yield_rate")
    good = _field(source, q, "output")
    total = _field(source, q, "total_output")
    output = good if good and _FIELDS["output"].search(q) else total or good
    if not metric or not output or dates is None or dates.loc[source.index].isna().any():
        return None
    aliases = {}
    for name in source:
        stem = re.sub(r"\s*(?:kg|公斤|千克)$", "", name, flags=re.I)
        if stem != name:
            aliases.setdefault(stem, []).append(name)
    formula = _ratio_formula(metric, source, aliases={stem: names[0] for stem, names in aliases.items()
                                                     if len(names) == 1 and stem not in source})
    amounts = _numeric_values(source[output])
    if formula is None or amounts.isna().any() or amounts.lt(0).any():
        return None
    days = dates.loc[source.index].dt.strftime("%Y-%m-%d")
    total_rate = _ratio_values(source, formula, pd.Series("total", index=source.index))
    daily_rates = _ratio_values(source, formula, days)
    if not total_rate or not daily_rates:
        return None
    daily = amounts.groupby(days).sum().to_dict()
    percent = {day: Decimal(value.numerator * 100) / Decimal(value.denominator) for day, value in daily_rates.items()}
    overall = total_rate["total"]
    rate = Decimal(overall.numerator * 100) / Decimal(overall.denominator)
    unit = _unit(output)
    label = _metric_base(metric)
    display_output = _format(amounts.sum(), locale, unit)
    display_rate = _format(rate, locale, "%", fixed=True)
    output_chart = _series_chart("line", output, unit, daily)
    rate_chart = _series_chart("line", label, "%", {day: percent.get(day) for day in daily})
    charts = [combine_bound_chart_axes(output_chart, rate_chart)] if output_chart and rate_chart else []
    table = _table([(_COPY[locale][-2],), (output, "number", unit), (label, "percent", "%")],
                   [[day, _number(value, locale), _number(percent[day], locale, percent=True) if day in percent else None]
                    for day, value in daily.items()], show_chart=bool(charts and charts[0]))
    items = [{"type": "metrics", "items": [{"label": output, "display": display_output},
                                         {"label": label, "display": display_rate}]}]
    if table and table["type"] == "table":
        items.append(table)
    return _answer(locale, [f"{output}: {display_output} · {label}: {display_rate}"], charts, items, scope)


def prepare_operational_rollup(question, frame, field_meta, locale):
    if frame.empty or not frame.columns.is_unique or locale not in _COPY:
        return None
    operation = _pick_operation(question, frame)
    if not operation:
        return None
    refusal = partial(upload_rollup_refusal, question, locale)
    date_col, dates = _date_column(frame, field_meta, allow_missing=True)

    def calculate():
        try:
            scoped = _scope(question, frame, field_meta, date_col, dates, operation)
        except PlanError:
            return refusal()
        if not scoped:
            return refusal()
        source, filters = scoped
        source = source.loc[_detail_rows(source, None)]
        if source.empty:
            return refusal()
        if operation == "yield":
            outcome = _weighted_output(source, question, locale, filters, dates)
        elif operation == "condition":
            outcome = _measurements(source, question, locale, filters, dates)
        else:
            outcome = _group_rollup(source, question, locale, filters, operation, date_col, dates, field_meta)
        return outcome or refusal()

    return calculate
