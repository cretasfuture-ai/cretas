"""Structured Blacklake metric answers for the unified AI entry (B476).

The Java tool already has the decision model's structured parameters (metric, dates, scope), and the page passes the same typed metric query. Both entries share the calculation and rendering.

Metric conventions (data definitions, not sentence rules):
- ``defects`` defaults to every stage and lists only non-zero entries (``_defect_summary``).
- ``good`` and ``defect_rate`` default to finished goods receipt (成品入库); ``defect_rate`` for
  finished goods is the whole-period rate.
- ``yield`` is the factory-wide work order yield shown on the production cost page; scope is ignored.
- ``process`` and ``all_stages`` both mean the per-stage breakdown (it includes 成品入库 as a stage).
"""
from dataclasses import dataclass
from datetime import date
from functools import partial

from common.ai_output_language import DEFAULT_AI_LOCALE
from smartbi.services import external_production as snapshots

from . import blacklake_ask, blacklake_yield, configured_blacklake_ask

METRICS = ("good", "defects", "defect_rate", "yield")
SCOPES = ("finished", "process", "all_stages")
_DEFAULT_SCOPE = {"good": "finished", "defects": "all_stages", "defect_rate": "finished", "yield": "finished"}
MAX_DAYS = 366


@dataclass(frozen=True)
class MetricQuery:
    metric: str
    start: date | None
    end: date | None
    scope: str | None = None
    unit: str = ""

    def resolved_scope(self) -> str:
        return self.scope or _DEFAULT_SCOPE[self.metric]

    def validate(self) -> None:
        if self.metric not in METRICS:
            raise ValueError(f"unsupported metric: {self.metric}")
        if self.scope is not None and self.scope not in SCOPES:
            raise ValueError(f"unsupported scope: {self.scope}")
        if (self.start is None) != (self.end is None):
            raise ValueError("both dates are required for a bounded range")
        if self.start is None:
            return
        if self.start > self.end:
            raise ValueError("startDate must not be after endDate")
        if (self.end - self.start).days + 1 > MAX_DAYS:
            raise ValueError(f"date range longer than {MAX_DAYS} days")


@dataclass(frozen=True)
class MetricAnswer:
    status: str  # answered | no_data | denied | not_configured
    text: str
    scope: str
    collected_at: str | None = None
    stale: bool = False


def _engine_scope(start: date | None, end: date | None) -> dict:
    # Rows are already limited to [start, end]; the chart engine only needs a month window that covers them.
    if start and start.year == end.year:
        return {"source": "business", "period_type": "month_range", "year": start.year,
                "start_month": start.month, "end_month": end.month}
    return {"source": "business", "period_type": "all", "year": (end or snapshots.business_today()).year,
            "start_month": 1, "end_month": 12}


def _period(start: date | None, end: date | None, tr) -> dict:
    scope = _engine_scope(start, end)
    label = (tr(f"{start} 至 {end}", f"{start} to {end}", f"Dal {start} al {end}") if start else
             tr("全部历史", "All available records", "Tutte le registrazioni disponibili"))
    period = configured_blacklake_ask._period_metadata(scope, label, start, end)
    if start and start.year != end.year:
        period.update(year=start.year, periodType="date_range", startMonth=start.month, endMonth=end.month)
    return period


async def answer(http_request, factory_id: str, query: MetricQuery, locale: str = DEFAULT_AI_LOCALE) -> MetricAnswer:
    query.validate()
    scope = query.resolved_scope()
    tr = partial(blacklake_ask.localized_text, locale)
    if not await snapshots.has_configured_blacklake(factory_id):
        return MetricAnswer("not_configured", tr("本厂未启用黑湖生产来源。", "This factory does not use Blacklake.",
                                                 "Questa fabbrica non usa Blacklake."), scope)
    if query.metric == "yield":
        reading = await blacklake_yield.read(http_request, factory_id, query.start, query.end, configured_source=True)
        return answer_yield(query.scope, reading, _period(query.start, query.end, tr), locale)

    data = await snapshots.load_external_production(factory_id, query.start, query.end, configured_source=True)
    result, _, _ = answer_production(query, data, data.rows if data else [], locale)
    return result


def answer_yield(query_scope, reading, period, locale, *, product=None) -> MetricAnswer:
    scope = query_scope or _DEFAULT_SCOPE["yield"]
    label = blacklake_ask.period_name(period, locale, exact_dates=True)
    if isinstance(reading, blacklake_yield.Denied):
        return MetricAnswer("denied", blacklake_yield.denied_text(reading, locale), scope)
    if reading is None:
        return MetricAnswer("no_data", blacklake_ask.no_data_answer(label, locale), scope)
    collected = blacklake_yield.collected_at(reading)
    text, answered = blacklake_yield.answer(reading, label, product, locale)
    tr = partial(blacklake_ask.localized_text, locale)
    return MetricAnswer("answered" if answered else "no_data",
                        text + configured_blacklake_ask._provenance(collected, reading["stale"], tr), scope,
                        _iso(collected), bool(reading["stale"]))


def report_intent(metric, scope, view, unit):
    if metric in {"yield", "stage_yield", "receipt_unit_cost"}:
        return blacklake_ask.ReportQuestion("cost" if metric == "receipt_unit_cost" else "yield")
    if metric not in {"good", "defects", "defect_rate"}:
        return None
    unit = blacklake_ask._unit(unit) if unit else ""
    if view == "ranking":
        return blacklake_ask.ReportQuestion("finished", "ranking", unit)
    kind = "compare" if view == "compare" else ("finished" if scope == "finished" else "process")
    return blacklake_ask.ReportQuestion(kind, metric, unit)


def answer_production(query: MetricQuery, data, rows, locale, *, view="summary", product=None):
    query.validate()
    scope = query.resolved_scope()
    tr = partial(blacklake_ask.localized_text, locale)
    period = _period(query.start, query.end, tr)
    label = blacklake_ask.period_name(period, locale, exact_dates=True)
    collected = data.collected_at if data else None
    stale = bool(data and data.stale)
    unit = blacklake_ask._unit(query.unit) if query.unit else ""
    charts, catalog = [], []
    if query.metric == "good" and view in {"summary", "products"}:
        localized = period if locale != DEFAULT_AI_LOCALE and scope == "finished" and view == "summary" and not unit else None
        text = configured_blacklake_ask.production_totals(
            rows, tr, stages=scope != "finished", by_product=view == "products", unit_scope=unit,
            metric="good", locale=locale, localized_period=localized)
        if text and localized is None:
            text = period["label"] + tr("：", ": ", ": ") + text
    else:
        intent = report_intent(query.metric, scope, view, unit)
        engine_scope = {**_engine_scope(query.start, query.end), "start_date": query.start, "end_date": query.end}
        text, charts, catalog = configured_blacklake_ask._report_answer(
            engine_scope, period, data, rows, product, locale,
            intent=intent, overall=query.metric == "defect_rate" and scope == "finished" and view == "summary",
            peak=view == "peak")
    provenance = configured_blacklake_ask._provenance(collected, stale, tr)
    result = MetricAnswer("answered" if text else "no_data",
                          (text or blacklake_ask.no_data_answer(label, locale)) + provenance,
                          scope, _iso(collected), stale)
    return result, charts, catalog


def _iso(value) -> str | None:
    return value.isoformat() if value else None
