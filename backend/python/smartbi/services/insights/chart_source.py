"""Resolve chart measure policy from a tenant-owned upload, never from chart text."""
from dataclasses import dataclass
from decimal import Decimal

from .chart_facts import chart_number, detail_label


@dataclass(frozen=True)
class ChartMeasure:
    metric: str
    unit: str
    price_class: str
    aggregation: str
    time_axis: bool
    stack_field: str | None = None


# Canonical field IDs are registered by the import pipeline. Do not use the
# display column name to decide access or infer a conversion.
_MEASURES = {
    "order_count": ("count", "单", "operating"),
    "bill_count": ("count", "单", "operating"),
    "store_count": ("count", "家", "operating"),
    "revenue": ("revenue", "", "monetary"),
    "total_amount": ("revenue", "", "monetary"),
    "total_cost": ("cost", "", "monetary"),
}
_QUANTITY = {"output_quantity", "good_quantity", "production_quantity", "sales_quantity"}
_PHYSICAL_UNITS = {"kg", "g", "t", "件", "箱", "袋", "盒", "卷", "瓶", "公斤", "千克", "吨"}
_UNIT_FIELDS = {"unit", "quantity_unit", "production_unit", "output_unit"}
_CURRENCY_FIELDS = {"currency", "currency_code", "currency_unit"}
_CURRENCIES = {"CNY": "元", "RMB": "元", "元": "元", "USD": "USD", "EUR": "EUR"}


async def resolve_upload_chart(dataset_id, factory_id, labels, values, stack=()) -> ChartMeasure | None:
    if dataset_id is None or not labels or len(labels) != len(values):
        return None
    from smartbi.config import get_pg_pool
    from smartbi.services.row_level_qa import TooManyRows, load_upload_frame

    pool = await get_pg_pool()
    if pool is None:
        return None
    async with pool.acquire() as conn:
        fields = await conn.fetch(
            """SELECT f.original_name, f.standard_name, f.is_measure, f.is_dimension, f.is_time,
                      f.agg_strategy, confirmed.user_confirmed_standard AS confirmed_standard
               FROM smart_bi_pg_field_definitions f
               JOIN smart_bi_pg_excel_uploads u ON u.id = f.upload_id
               LEFT JOIN smart_bi_mapping_review_queue confirmed
                 ON confirmed.upload_id = u.id AND confirmed.factory_id = u.factory_id
                 AND confirmed.column_name = LOWER(BTRIM(f.original_name))
                 AND confirmed.review_status = 'CONFIRMED'
               WHERE u.id = $1 AND u.factory_id = $2""",
            dataset_id, factory_id,
        )
        measures = [f for f in fields if f["is_measure"]
                    and f["standard_name"] == f["confirmed_standard"]
                    and f["standard_name"] in (_MEASURES.keys() | _QUANTITY)]
        dimensions = [f for f in fields if f["is_dimension"] or f["is_time"]]
        if not measures or not dimensions or len(measures) * len(dimensions) > 64:
            return None
        try:
            frame = await load_upload_frame(conn, dataset_id, factory_id)
        except TooManyRows:
            return None
    return match_upload_chart(frame, fields, measures, dimensions, labels, values, stack)


def match_upload_chart(frame, fields, measures, dimensions, labels, values, stack=()) -> ChartMeasure | None:
    plotted = dict(zip(labels, map(chart_number, values)))
    if len(plotted) != len(labels) or not all(detail_label(label) for label in labels):
        return None

    def registered_units(codes):
        columns = [f["original_name"] for f in fields if f["standard_name"] == f["confirmed_standard"]
                   and f["standard_name"] in codes and f["original_name"] in frame]
        if any(frame[col].isna().any() for col in columns):
            return set()
        return {str(unit).strip() for col in columns for unit in frame[col].unique()}

    units = registered_units(_UNIT_FIELDS)
    currencies = registered_units(_CURRENCY_FIELDS)
    matches: set[ChartMeasure] = set()
    for measure in measures:
        name, code, aggregation = (measure[k] for k in ("original_name", "standard_name", "agg_strategy"))
        if name not in frame or aggregation not in {"sum", "avg", "max"}:
            continue
        if stack and aggregation != "sum":
            continue
        if code in _QUANTITY:
            if len(units) != 1 or not units <= _PHYSICAL_UNITS:
                continue
            metric, unit, price_class = "quantity", next(iter(units)), "operating"
        else:
            metric, unit, price_class = _MEASURES[code]
            if price_class == "monetary":
                if len(currencies) != 1 or not currencies <= _CURRENCIES.keys():
                    continue
                unit = _CURRENCIES[next(iter(currencies))]
        for dim in dimensions:
            category = dim["original_name"]
            if category == name or category not in frame:
                continue
            totals: dict[str, list[Decimal]] = {}
            for key, raw in zip(frame[category], frame[name]):
                label = str(key).strip()
                if label not in plotted or not detail_label(label):
                    continue
                point = chart_number(raw)
                if point is not None:
                    totals.setdefault(label, []).append(point)
            computed = {
                key: max(rows) if aggregation == "max" else sum(rows) / len(rows) if aggregation == "avg" else sum(rows)
                for key, rows in totals.items()
            }
            if computed.keys() == plotted.keys() and all(
                plotted[key] is not None and abs(value - plotted[key]) <= Decimal("0.000000001")
                for key, value in computed.items()
            ):
                stack_fields = verified_stack_fields(frame, fields, category, name, labels, stack) if stack else [None]
                for stack_field in stack_fields:
                    matches.add(ChartMeasure(metric, unit, price_class, aggregation, bool(dim["is_time"]), stack_field))
    return next(iter(matches)) if len(matches) == 1 else None


def verified_stack_fields(frame, fields, category, measure, labels, stack):
    groups = {name.strip(): tuple(map(chart_number, values)) for name, values in stack}
    if len(groups) != len(stack) or not all(detail_label(name) for name in groups):
        return []
    candidates = [field["original_name"] for field in fields
                  if field["original_name"] in frame and field["original_name"] not in {category, measure}
                  and field["is_dimension"] and not field["is_time"] and field["confirmed_standard"]
                  and field["standard_name"] == field["confirmed_standard"]]
    if len(candidates) > 8:
        return []
    matches = []
    for column in candidates:
        totals: dict[tuple[str, str], Decimal] = {}
        extra_group = False
        for raw_category, raw_group, raw_value in zip(frame[category], frame[column], frame[measure]):
            label, group = str(raw_category).strip(), str(raw_group).strip()
            if label not in labels or not detail_label(group):
                continue
            point = chart_number(raw_value)
            if point is None:
                continue
            if group not in groups:
                extra_group = True
                break
            key = (label, group)
            totals[key] = totals.get(key, Decimal(0)) + point
        if not extra_group and all(
            len(values) == len(labels) and all(
                value is not None and abs(totals.get((label, name), Decimal(0)) - value) <= Decimal("0.000000001")
                for label, value in zip(labels, values)
            ) for name, values in groups.items()
        ) and all(any(group == name for _, group in totals) for name in groups):
            matches.append(column)
    return matches
