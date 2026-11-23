"""Read-time price projection for dashboard responses (the Python twin of Java DashboardPriceProjection).

Whether a caller is restricted is decided only by ``can_view_insight_prices``; this module decides what a
restricted caller still gets. It works on a copy of the serialized response, so cached payloads stay whole and
a priced response leaves the route byte for byte as before.

Two modes:
* ``dashboard``  deny by default: a number survives only when its name proves it is an operating count or rate.
* ``operations`` production / quality boards: everything except amounts survives.
"""
from __future__ import annotations

import json
import logging
import re
from typing import Any, Callable, Optional, Sequence

from fastapi import Request, Response
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute

from smartbi.services import insight_price_visibility
from smartbi.services.insight_price_visibility import contains_amount, contains_amount_label
from smartbi_compat._rbac_strip import _is_money_key

logger = logging.getLogger(__name__)

HIDDEN_MARKER = "amountsHidden"

# discount / account only look like counts.
_OPERATING_NAME = re.compile(
    r"^.*(?:(?<!ac)(?<!dis)counts?|quantity|qty"
    r"|(?:yield|pass|fpy|oee|defect|qualified|scrap|on_?time|utilization)(?:_?(?:rate|ratio|pct))?"
    r"|单数|数量|件数|人数|家数|户数|次数|天数|批数|单量|件量|门店数|账单数|客户数|网点数|产量|销量|重量|库存量"
    r"|良率|合格率|不良率|出成率|直通率|及时率|准时率|稼动率|利用率)(?:\s*[（(][^（()）]*[）)])?$",
    re.IGNORECASE,
)
_MONEY_NAME = re.compile(
    r"[¥￥$€£]|金额|价|总额|销售额|采购额|订单额|营业|费用|支出|租金|工资|薪|税|账款|欠款|回款|货款|产值|货值|价值|余额|额度"
    r"|单均|人民币|万元|千元|亿元|元(?:[/／每]|$|[）)])"
    r"|margin|(?:^|_)roi(?:_|$)|bill_?value|(?:^|_)aov(?:_|$)|balance|spend|debt|rent(?:$|_)|bonus|tax|labou?r_?"
    r"|(?:inventory|stock|order)_?value|currency|prezz|import[oi]|ricav|fatturat|\byuan\b|\b(?:cny|rmb|usd|eur)\b",
    re.IGNORECASE,
)
# Sales order / quantity counters contain "sales" yet are not amounts.
_SALES_COUNT = re.compile(r"sales_?(?=(?:order_?)?(?:count|qty|quantity))", re.IGNORECASE)
_COUNT_UNITS = frozenset(
    "单 家 个 件 次 笔 人 天 条 箱 袋 包 瓶 盒 只 台 份 张 桌 位 批 kg g t 吨 千克 公斤 斤 克 升 ml l".split()
)
_CARD_NAMES = ("key", "title", "label", "name", "metric", "metricCode", "metricName")
_MEASURE_NAMES = ("yAxisField", "yaxisField", "yField", "yAxisLabel", "measure", "measureField", "valueField")
_LABEL_KEYS = frozenset({
    "name", "label", "title", "dimension", "nextDimension", "parentDimension", "parentValue", "filterValue",
    "drillPath", "unit", "category", "status", "key", "id", "customerName", "productName", "storeName",
})
_CONTROL_NUMBERS = frozenset({"level", "code", "page", "size", "year", "month", "week", "day", "hour"})
_ID_KEY = re.compile(r"(?:^id|_id|Id|_code|Code)$")
_NOTE_TEXTS = ("title", "message", "description", "suggestion", "metric", "impact")
_DATE = re.compile(r"\d{4}-(?:W\d{1,2}|\d{2}(?:-\d{2}(?:[T ][0-9:.+Z-]+)?)?)")
_LETTER = re.compile(r"[^\W\d_]")


def names_money(text: Any) -> bool:
    if not isinstance(text, str):
        return False
    bare = _SALES_COUNT.sub("", text)
    return _is_money_key(bare) or bool(_MONEY_NAME.search(bare))


def names_operating(text: Any) -> bool:
    return isinstance(text, str) and not names_money(text) and bool(_OPERATING_NAME.match(text.strip()))


def safe_text(text: str) -> bool:
    return not (contains_amount(text, include_unqualified=True) or contains_amount_label(text)
                or names_money(text))


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _texts(node: dict, keys: Sequence[str]) -> list[str]:
    return [node[key] for key in keys if isinstance(node.get(key), str)]


def operating_card(card: dict) -> bool:
    unit, names = card.get("unit"), _texts(card, _CARD_NAMES)
    if names_money(unit) or any(map(names_money, names)) or names_money(card.get("formatPattern")):
        return False
    return any(map(names_operating, names)) or (isinstance(unit, str) and unit.strip().lower() in _COUNT_UNITS)


def _free_of_money(node: Any) -> bool:
    if isinstance(node, dict):
        return all(not names_money(key) and _free_of_money(value) for key, value in node.items())
    if isinstance(node, list):
        return all(map(_free_of_money, node))
    return not names_money(node)


def operating_chart(chart: Any) -> bool:
    """A chart survives only when every measure it names is an operating one and nothing in it names money."""
    if not isinstance(chart, dict) or not _free_of_money(chart):
        return False
    option = chart.get("config") if isinstance(chart.get("config"), dict) else chart
    measures = _texts(chart, _MEASURE_NAMES)
    axis = option.get("yAxis")
    if isinstance(axis, dict):
        measures += _texts(axis, ("name",))
    series = option.get("series")
    for item in series if isinstance(series, list) else []:
        if not isinstance(item, dict) or not isinstance(item.get("name"), str):
            return False
        measures.append(item["name"])
    rows = chart.get("data")
    if isinstance(rows, list) and measures:
        # A row may carry extra columns next to the named measure.
        for row in rows:
            if isinstance(row, dict) and any(_number(v) and k not in measures for k, v in row.items()):
                return False
    return bool(measures) and all(map(names_operating, measures))


def _is_card(node: dict) -> bool:
    return any(key in node for key in ("rawValue", "metricCode", "formattedValue")) or (
        "value" in node and ("unit" in node or "key" in node)
    )


def _is_chart(node: dict) -> bool:
    return any(key in node for key in ("chartType", "echartsOption", "yAxisField", "yaxisField")) or (
        "series" in node and any(key in node for key in ("xAxis", "yAxis", "title"))
    )


def _ordered(key: str) -> bool:
    name = key.lower()
    return "rank" in name or name.startswith("top")


def _deny(key: str, node: Any) -> Any:
    if isinstance(node, dict):
        if _ordered(key):
            return {}
        if _is_chart(node):
            return node if operating_chart(node) else {}
        return {name: _deny(str(name), value) for name, value in node.items()}
    if isinstance(node, list):
        # Rows carrying a rank are sorted by amount: nulling the value alone would leave the order behind.
        if _ordered(key) or any(isinstance(item, dict) and "rank" in item for item in node):
            return []
        kept = []
        for item in node:
            if isinstance(item, dict) and _is_chart(item):
                if operating_chart(item):
                    kept.append(item)
            elif isinstance(item, dict) and _is_card(item):
                if operating_card(item):
                    kept.append({k: v for k, v in item.items() if not isinstance(v, str) or k in _LABEL_KEYS
                                 or k in ("value", "formattedValue", "trend") or safe_text(v)})
            elif isinstance(item, dict) and ("message" in item or "description" in item) and not all(
                map(safe_text, _texts(item, _NOTE_TEXTS))
            ):
                continue  # an alert or advice about money: blanking its text would leave an empty row
            else:
                view = _deny(key, item)
                if view not in (None, {}) or item in (None, {}):
                    kept.append(view)
        return kept
    if _number(node):
        return node if names_operating(key) or key in _CONTROL_NUMBERS or _ID_KEY.search(key) else None
    if isinstance(node, str):
        if _DATE.fullmatch(node) or not node:
            return node
        if key in _LABEL_KEYS or _ID_KEY.search(key):
            return node if _LETTER.search(node) and not names_money(node) and not contains_amount(node) else None
        return node if safe_text(node) else None
    return node


def _drop_money(key: str, node: Any) -> Any:
    if isinstance(node, dict):
        if (_is_card(node) and any(map(names_money, _texts(node, _CARD_NAMES) + [node.get("unit")]))) or (
            _is_chart(node) and not _free_of_money(node)
        ):
            return {}
        return {name: _drop_money(str(name), value) for name, value in node.items()
                if not (names_money(str(name)) and isinstance(value, (dict, list)))} | {
            name: None for name, value in node.items() if names_money(str(name)) and not isinstance(value, (dict, list))
        }
    if isinstance(node, list):
        views = [(item, _drop_money(key, item)) for item in node]
        return [view for item, view in views if view != {} or item == {}]
    if isinstance(node, str):
        return None if contains_amount(node) else node
    return node


def restrict(data: Any, mode: str = "dashboard") -> Any:
    view = _drop_money("", data) if mode == "operations" else _deny("", data)
    if isinstance(view, dict):
        view = {**view, HIDDEN_MARKER: True}
    return view


def restrict_summary(summary: Any) -> Any:
    """Upload quick summary: per-column statistics stay only for columns that are operating quantities."""
    if not isinstance(summary, dict):
        return None
    view = {key: _deny(key, value) for key, value in summary.items() if key != "columns"}
    if isinstance(summary.get("columns"), list):
        view["columns"] = [
            column for column in summary["columns"]
            if isinstance(column, dict) and (
                names_operating(column.get("name"))
                or not (names_money(column.get("name")) or any(
                    column.get(stat) is not None for stat in ("sum", "mean", "min", "max", "median", "std", "topValues")))
            )
        ]
    return view


async def amounts_visible(request: Request) -> bool:
    try:
        return await insight_price_visibility.can_view_insight_prices(request)
    except Exception as exc:  # any fault in the check means restricted
        logger.warning("Dashboard price check failed (%s); using restricted data", type(exc).__name__)
        return False


def _project_body(body: Any, mode: str) -> Any:
    if isinstance(body, dict) and "success" in body and "data" in body:
        return {**body, "data": restrict(body["data"], mode)}
    return restrict(body, mode)


def price_projected_route(
    mode: str = "dashboard", *, jwt_only: bool = False, skip: Sequence[str] = (),
) -> type[APIRoute]:
    """Route class whose successful JSON responses lose amounts for callers without price access.

    ``jwt_only`` leaves trusted Java calls alone (Java projects its own responses); ``skip`` lists path suffixes
    that carry their own projection.
    """

    class PriceProjectedRoute(APIRoute):
        def get_route_handler(self) -> Callable:
            handle = super().get_route_handler()
            if any(self.path.endswith(suffix) for suffix in skip):
                return handle

            async def projected(request: Request) -> Response:
                response = await handle(request)
                trusted = jwt_only and getattr(request.state, "auth_method", None) == "internal"
                if trusted or response.status_code >= 300 or not isinstance(response, JSONResponse):
                    return response
                if await amounts_visible(request):
                    return response
                body = _project_body(json.loads(response.body), mode)
                headers = {k: v for k, v in response.headers.items()
                           if k.lower() not in {"content-length", "content-type", "etag"}}
                return JSONResponse(body, status_code=response.status_code, headers=headers,
                                    background=response.background)

            return projected

    return PriceProjectedRoute


def first_chart_config(charts: Any) -> Optional[Any]:
    return charts[0].get("config") if isinstance(charts, list) and charts and isinstance(charts[0], dict) else None
