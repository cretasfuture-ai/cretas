"""Compute chart facts and render only program-owned text."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from decimal import Decimal, ROUND_HALF_UP, localcontext
from typing import TYPE_CHECKING

from smartbi.services.insight_price_visibility import contains_amount_label, is_price_label
from smartbi.services.dashboard_price_projection import names_money, names_operating

if TYPE_CHECKING:
    from .chart_insight_service import ChartInsightContext


OPERATING_METRICS = frozenset({"quantity", "count", "weight", "duration"})
OPERATING_UNITS = frozenset({"", "%", "kg", "g", "t", "lb", "件", "个", "单", "笔", "箱", "盒", "袋", "包", "卷", "瓶", "桶", "吨", "千克", "克", "次", "小时", "分钟", "天"})
CONNECTORS = {"zh-CN": "另外，", "en-US": "Also, ", "it-IT": "Inoltre, "}


def can_build_facts(ctx: ChartInsightContext) -> bool:
    return ctx.permission_tier == "finance_visible" or (
        (ctx.y_metric in OPERATING_METRICS or (ctx.y_metric in {"pct", "rate"} and names_operating(ctx.series_metric)))
        and ctx.series_unit in OPERATING_UNITS
        and not contains_amount_label(ctx.series_metric)
        and not names_money(ctx.series_metric)
        and not any(contains_amount_label(label) or is_price_label(label) or names_money(label) for label in ctx.series_labels)
    )


@dataclass(frozen=True)
class ChartFact:
    id: str
    relation: str
    metric: str
    aggregation: str
    entities: tuple[str, ...]
    periods: tuple[str, ...]
    value: Decimal
    unit: str
    precision: int
    denominator: Decimal | None
    direction: str

    def record(self) -> dict:
        data = asdict(self)
        data["value"] = str(self.value)
        data["denominator"] = None if self.denominator is None else str(self.denominator)
        return data


def build_facts(ctx: ChartInsightContext) -> list[ChartFact]:
    if not can_build_facts(ctx) or len(ctx.series_values) != len(ctx.series_labels):
        return []
    labels = [label.strip() for label in ctx.series_labels]
    if len(set(labels)) != len(labels) or not all(labels):
        return []

    points = [Decimal(str(v)) if v is not None else None for v in ctx.series_values]
    points = [v if v is not None and v.is_finite() else None for v in points]
    present = [(label, value) for label, value in zip(labels, points) if value is not None]
    if not present:
        return []

    unit = ctx.series_unit or {"pct": "%", "rate": "%"}.get(ctx.y_metric, "")
    time = ctx.x_dim == "time"
    metric = ctx.series_metric or ctx.y_metric
    facts: list[ChartFact] = []

    def add(relation, names, value, display_unit=unit, precision=2, denominator=None, direction="neutral"):
        facts.append(ChartFact(
            f"F{len(facts) + 1}", relation, metric, ctx.aggregation,
            () if time else tuple(names), tuple(names) if time else (),
            value, display_unit, precision, denominator, direction,
        ))

    def change(relation, a, b):
        left, base = a
        right, current = b
        if base is None or current is None:
            return
        delta = current - base
        direction = "up" if delta > 0 else "down" if delta < 0 else "flat"
        add(relation + "_difference", (left, right), delta, "pp" if unit == "%" else unit,
            direction=direction)
        if base > 0 and unit != "%":
            add(relation + "_percent", (left, right), delta / base * 100, "%", 1, base, direction)

    high = max(value for _, value in present)
    low = min(value for _, value in present)
    leaders = tuple(label for label, value in present if value == high)
    low_name = next(label for label, value in present if value == low)
    complete = len(present) == len(points)
    if len(present) > 1 and complete:
        add("tie" if len(leaders) > 1 else "highest", leaders, high)
    else:
        add("point", (leaders[0],), high)

    if time:
        if len(points) > 2:
            change("first_last", (labels[0], points[0]), (labels[-1], points[-1]))
        if len(points) > 1:
            change("adjacent", (labels[-2], points[-2]), (labels[-1], points[-1]))
    elif complete and high > low:
        names = (leaders[0], low_name)
        if unit == "%":
            add("percentage_points", names, high - low, "pp", direction="up")
        elif low > 0:
            add("is_multiple", names, high / low, "multiple", 1, low, "up")
            add("more_multiple", names, (high - low) / low, "multiple", 1, low, "up")

    if complete and low >= 0 and unit != "%" and ctx.aggregation in {"sum", "count", "avg", "daily_avg"}:
        total = sum(value for _, value in present)
        if total > 0 and len(present) > 1:
            relation = "average_point_share" if ctx.aggregation in {"avg", "daily_avg"} else "share"
            add(relation, (leaders[0],), high / total * 100, "%", 1, total)
    return facts


_METRICS = {
    "quantity": ("数量", "Quantity", "Quantità"), "count": ("计数", "Count", "Conteggio"),
    "revenue": ("营收", "Revenue", "Ricavi"), "cost": ("成本", "Cost", "Costi"),
    "profit": ("利润", "Profit", "Utile"), "margin": ("毛利", "Margin", "Margine"),
    "pct": ("比率", "Rate", "Tasso"), "rate": ("比率", "Rate", "Tasso"),
    "weight": ("重量", "Weight", "Peso"), "duration": ("时长", "Duration", "Durata"),
    "other": ("指标", "Measure", "Misura"),
}
_AGGREGATIONS = {"sum": ("合计", "total", "totale"), "avg": ("平均", "average", "media"),
                 "daily_avg": ("日均", "daily average", "media giornaliera"),
                 "max": ("最高值", "maximum", "massimo"), "count": ("计数", "count", "conteggio")}
_SENTENCES = {
    "point": ("{a}为 {v}", "{a} recorded {v}", "{a} ha registrato {v}"),
    "highest": ("{a}最高，为 {v}", "{a} was highest at {v}", "{a} ha il valore più alto, {v}"),
    "tie": ("{a}并列最高，均为 {v}", "{a} tied for highest at {v}", "{a} sono a pari merito con il valore più alto, {v}"),
    "is_multiple": ("{a}是{b}的 {v} 倍", "{a} was {v} times as high as {b}", "{a} è pari a {v} volte {b}"),
    "more_multiple": ("{a}比{b}多 {v} 倍", "{a} exceeded {b} by {v} times the value of {b}", "{a} supera {b} di {v} volte il valore di {b}"),
    "share": ("{a}占图内合计的 {v}", "{a} accounted for {v} of the chart total", "{a} rappresenta il {v} del totale del grafico"),
    "average_point_share": ("{a}占图中各平均值之和的 {v}", "{a} accounted for {v} of the sum of the displayed averages", "{a} rappresenta il {v} della somma delle medie mostrate"),
    "percentage_points": ("{a}比{b}高 {v}", "{a} was {v} above {b}", "{a} supera {b} di {v}"),
    "first_last": ("从首期{a}到末期{b}，{direction}", "From first period {a} to last period {b}, {direction}", "Dal primo periodo {a} all’ultimo {b}, {direction}"),
    "adjacent": ("{b}较图中上一期{a}，{direction}", "In {b} compared with the previous plotted period {a}, {direction}", "Nel periodo {b} rispetto al precedente nel grafico {a}, {direction}"),
}
_DIRECTIONS = {"up": ("上升 {v}", "up {v}", "in aumento di {v}"),
               "down": ("下降 {v}", "down {v}", "in calo di {v}"),
               "flat": ("持平", "unchanged", "invariato")}


def render_fact(fact: ChartFact, locale: str) -> str:
    lang = {"zh-CN": 0, "en-US": 1, "it-IT": 2}.get(locale, 0)
    directional = fact.relation.startswith(("first_last_", "adjacent_"))
    value = abs(fact.value) if directional else fact.value
    display_unit = fact.unit
    if lang and display_unit in {"亿元", "万元", "元", "¥", "￥"}:
        value *= {"亿元": 100000000, "万元": 10000}.get(display_unit, 1)
        display_unit = "CNY"
    with localcontext() as context:
        context.prec = max(28, abs(value.adjusted()) + fact.precision + 3)
        rounded = value.quantize(Decimal(1).scaleb(-fact.precision), rounding=ROUND_HALF_UP)
    number = format(rounded, ",f")
    if lang == 2:
        number = number.translate(str.maketrans(",.", ".,"))
    unit = ((" 个百分点", " percentage points", " punti percentuali")[lang]
            if display_unit == "pp" else "" if display_unit in {"", "multiple"}
            else "%" if display_unit == "%" else f" {display_unit}")
    names = fact.entities or fact.periods
    a = ("、" if lang == 0 else ", ").join(names) if fact.relation == "tie" else names[0]
    b = names[1] if len(names) > 1 else ""
    relation = fact.relation.removesuffix("_difference").removesuffix("_percent")
    direction = _DIRECTIONS.get(fact.direction, ("", "", ""))[lang].format(v=number + unit)
    sentence = _SENTENCES[relation][lang].format(a=a, b=b, v=number + unit, direction=direction)
    metric = _METRICS[fact.metric][lang] if fact.metric in _METRICS else fact.metric
    aggregation = _AGGREGATIONS.get(fact.aggregation, ("", "", ""))[lang]
    label = f"{metric}{aggregation}" if lang == 0 else " ".join(filter(None, (metric, aggregation)))
    return f"{label} · {sentence}{'。' if lang == 0 else '.'}"


def select_facts(facts: list[ChartFact], answer: dict | None) -> list[tuple[ChartFact, str]]:
    """Each row is independent. No model-supplied prose is ever sent to the renderer."""
    rows = answer.get("selections") if answer else None
    if not isinstance(rows, list):
        return []
    by_id = {fact.id: fact for fact in facts}
    selected = []
    for row in rows:
        if not isinstance(row, dict) or set(row) - {"id", "direction", "connector"}:
            continue
        fact_id = row.get("id")
        fact = by_id.get(fact_id) if isinstance(fact_id, str) else None
        connector = row.get("connector", "")
        if fact is None or row.get("direction", fact.direction) != fact.direction or connector not in ("", "also"):
            continue
        selected.append((by_id.pop(fact_id), connector))
        if len(selected) == 3:
            break
    return selected


def render_selection(selected: list[tuple[ChartFact, str]], locale: str) -> str:
    return " ".join(
        (CONNECTORS.get(locale, "") if index and connector == "also" else "") + render_fact(fact, locale)
        for index, (fact, connector) in enumerate(selected)
    )
