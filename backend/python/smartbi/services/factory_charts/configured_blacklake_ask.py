"""Resolve factory production questions against the configured Blacklake feed."""
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import logging
import re
from types import SimpleNamespace

from smartbi.services import external_production as snapshots
from . import blacklake_ask, blacklake_cost, blacklake_production, conversation, engine
from .sources import dates


logger = logging.getLogger(__name__)
_LAST_WEEK = {"上周", "上一周", "上星期", "上个星期", "上礼拜"}
_THIS_WEEK = {"本周", "这周", "本星期", "这个星期", "本礼拜"}
_DAYS = re.compile("|".join([*sorted(_LAST_WEEK | _THIS_WEEK), "今天", "昨天", "昨日", "前天"]))
_ISO_DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b", re.ASCII)
_UNSUPPORTED_DATE = re.compile(r"\d+\s*日|上上周|下周|下星期|下个月|下月|\d+\s*周|周[一二三四五六日天]|(?:近|过去)\S*(?:天|周)")


@dataclass
class Answer:
    scope: dict
    period: dict
    text: str
    status: str = "answered"
    subjects: list | None = None
    subject_label: str | None = None
    source_label: str = snapshots.SOURCE_LABEL
    charts: list = field(default_factory=list)
    catalog_charts: list = field(default_factory=list)
    period_error: str | None = None
    subject_pending: bool = False


def _metric(question: str) -> str | None:
    if conversation.is_joint_intent(question):
        return "joint" if re.search(r"生产|产量|工单|出成率", question) else None
    if re.search(r"应收|应付|利润|营收|收入|毛利|销售|库存|采购", question):
        return None
    report = blacklake_ask.recognize(question)
    if report and report.kind != "cost":
        return "report"
    if "成本" in question:
        return "cost"
    if "工单" in question:
        return "orders"
    if "出成率" in question:
        return "yield"
    if re.search(r"产量|产出|成品入库|良品量|不良数量|不良率", question):
        return "production"
    return None


def _period_metadata(scope: dict, label: str, start: date | None = None, end: date | None = None) -> dict:
    return {
        "label": label, "year": scope["year"], "periodType": scope["period_type"],
        "startMonth": scope["start_month"], "endMonth": scope["end_month"],
        "startDate": start.isoformat() if start else None, "endDate": end.isoformat() if end else None,
    }


def _period(request, scope: dict, pending_period: str | None, question: str) -> tuple[dict, dict, date | None, date | None]:
    if _UNSUPPORTED_DATE.search(question):
        raise ValueError("请用上周、本周或 YYYY-MM-DD 日期范围提问")
    today = snapshots.business_today()
    monday = today - timedelta(days=today.weekday())
    short = _DAYS.findall(question)
    iso = _ISO_DATE.findall(question)
    natural_scope, error = conversation.resolve_period(question, scope)
    if error:
        raise ValueError(error)
    if len(short) > 1 or len(iso) > 2 or ((short or iso) and natural_scope != scope):
        raise ValueError("问题包含多个期间，请明确一个日期范围")
    if short and iso:
        raise ValueError("问题包含多个期间，请明确一个日期范围")
    explicit = request.period_type is not None or any(
        value is not None for value in (request.year, request.start_month, request.end_month)
    )
    if pending_period and not (iso or short or explicit or natural_scope != scope):
        raise ValueError(pending_period)
    if iso:
        try:
            start, end = date.fromisoformat(iso[0]), date.fromisoformat(iso[-1])
        except ValueError as exc:
            raise ValueError("日期无效，请输入实际存在的 YYYY-MM-DD 日期") from exc
    elif short:
        token = short[0]
        if token in _LAST_WEEK:
            start, end = monday - timedelta(days=7), monday - timedelta(days=1)
        elif token in _THIS_WEEK:
            start, end = monday, today
        else:
            start = end = today - timedelta(days={"今天": 0, "昨天": 1, "昨日": 1, "前天": 2}[token])
    elif scope.get("blacklakeDates") and natural_scope == scope and not explicit:
        start, end = (date.fromisoformat(value) for value in scope["blacklakeDates"])
    else:
        start, end = dates(SimpleNamespace(**natural_scope))

    if explicit and request.period_type != "all":
        explicit_start, explicit_end = dates(SimpleNamespace(**scope))
        if (start, end) != (explicit_start, explicit_end) and (
            explicit_start is None or start is None or end is None or not explicit_start <= start <= end <= explicit_end
        ):
            raise ValueError("问题中的日期与所选期间不一致，请只指定一个期间")
    if start and end and start > end:
        raise ValueError("开始日期不能晚于结束日期")
    resolved = dict(natural_scope)
    resolved.pop("blacklakeDates", None)
    if start and end:
        resolved["blacklakeDates"] = [start.isoformat(), end.isoformat()]
    label = f"{start} 至 {end}" if start and end else "全部历史"
    return resolved, _period_metadata(resolved, label, start, end), start, end


def _provenance(collected, stale: bool) -> str:
    if not collected:
        return " 来源：黑湖，快照尚未同步。"
    freshness = "数据未更新 · " if stale else ""
    return f" 来源：黑湖 · {freshness}采集于 {snapshots.collected_label(collected)}。"


def _products(rows) -> list[dict]:
    products = {}
    for row in rows:
        code = row["product_code"]
        if code and code not in products:
            name = row["product_name"] or code
            products[code] = {
                "id": engine._subject_id("id", f"blacklake:{code}"),
                "label": f"{name} · {code}" if name != code else code, "sku": code,
            }
    return list(products.values())


def _production_answer(rows, question: str) -> str | None:
    stages = bool(re.search(r"工序|各道|每道", question)) and snapshots.FINISHED_PROCESS not in question
    by_product = bool(re.search(r"各产品|每种|每个产品|按产品|产品.*(?:产量|产出)|产品排行|产品排名", question))
    unit_match = blacklake_ask._UNIT_SCOPE.search(question)
    unit_scope = blacklake_ask._unit(unit_match[1]) if unit_match else ""
    totals = defaultdict(lambda: [Decimal(0), Decimal(0)])
    for row in rows:
        if not stages and row["process_name"] != snapshots.FINISHED_PROCESS:
            continue
        unit = row["unit"]
        if not unit or (unit_scope and blacklake_ask._unit(unit) != unit_scope):
            continue
        product = row["product_name"] or row["product_code"]
        if product and row["product_code"] and row["product_code"] != product:
            product = f"{product} · {row['product_code']}"
        label = " / ".join(part for part in (row["process_name"] if stages else "", product if by_product else "") if part)
        total = totals[label, unit]
        total[0] += row["good_qty"]
        total[1] += row["defect_qty"]
    if not totals:
        return None
    if len(totals) > 100:
        raise ValueError("产品和单位分组超过100项，请缩小日期或指定产品")
    metric = "不良率" if "不良率" in question else "不良数量" if "不良" in question else "良品量"
    values = []
    for (label, unit), (good, defects) in sorted(totals.items()):
        if metric == "不良率":
            rate = snapshots.defect_rate(good, defects)
            value = f"{rate:.2f}%" if rate is not None else "无记录"
            label = f"{label}（{unit}）"
        else:
            amount = defects if metric == "不良数量" else good
            value = f"{amount.normalize():f} {unit}"
        values.append(f"{label} {value}".strip())
    basis = "按工序分别统计" if stages else "成品入库"
    return f"{basis}{metric}：{'；'.join(values)}。"


def _cost_answer(rows, question: str) -> str | None:
    if not rows:
        return None
    if "单位成本" in question:
        groups = defaultdict(list)
        for row in rows:
            if row["output_unit"] and (row["output_qty"] or 0) > 0 and (row["unit_cost"] or 0) > 0:
                if (row["material_cost"] or 0) >= 0 and (row["total_cost"] or 0) >= 0:
                    groups[row["output_unit"]].append((row["output_qty"], row["unit_cost"]))
        if not groups:
            return None
        values = [f"{sum(qty * cost for qty, cost in entries) / sum(qty for qty, _ in entries):.4f} 元/{unit}"
                  for unit, entries in sorted(groups.items())]
        return (f"工单加权单位成本：{'；'.join(values)}。按黑湖上报单价和工单产出量加权，"
                "排除负材料或负总成本、缺少正单价或有效产出量的工单，不含制费。")
    column = "material_cost" if re.search(r"材料成本|原料成本", question) else (
        "labor_cost" if "人工成本" in question else "total_cost"
    )
    label = {"material_cost": "材料成本", "labor_cost": "人工成本", "total_cost": "工单总成本"}[column]
    values = [row[column] for row in rows if row[column] is not None]
    if not values:
        return None
    return f"{label} {sum(values):.2f} 元（按有记录的工单计算净额，计入负金额，不含制费）。"


def _report_answer(question, scope, period, snapshot, rows, product):
    intent = blacklake_ask.recognize(question)
    label = period["label"] if _DAYS.search(question) or _ISO_DATE.search(question) else blacklake_ask.period_name(period)
    stages = {row["process_name"] for row in rows}
    limited = blacklake_ask.limited_answer(intent, label, stages, product)
    if limited or not rows:
        return limited, [], []
    dataset = blacklake_production.dataset_for(snapshot, rows)
    candidates, _ = engine.build([dataset], SimpleNamespace(**scope), False)
    selected_ids = set(intent.select(conversation.semantic_catalog(candidates)))
    selected = [row for row in candidates if row["id"] in selected_ids]
    result = blacklake_ask.render(question, intent, selected, candidates, label)
    charts = selected if intent.metric in {"good", "defects"} and intent.kind != "compare" else []
    return result, charts, candidates


async def answer(
    request, http_request, factory_id: str, scope: dict, source: str, *, require_subject: bool = False,
    pending_period: str | None = None, scope_error: str | None = None,
) -> Answer | None:
    if source != "business":
        return None
    metric_question = request.question
    metric = _metric(metric_question)
    was_blacklake = scope.get("configuredExternalSource") == "blacklake"
    source_pending = scope.get("configuredExternalSource") == "unverified"
    retry = request.question.strip() in {"重试", "重新查询"}
    reuse_question = require_subject or pending_period or source_pending or (was_blacklake and retry)
    if not metric and reuse_question and not conversation.is_cancel(request.question):
        metric_question = scope.get("blacklakePendingQuestion", "")
        metric = _metric(metric_question)
    if not metric and not (was_blacklake or source_pending):
        return None
    from fastapi import HTTPException
    from smartbi_compat._rbac_role import ANALYTICS_READ_ROLES

    if getattr(http_request.state, "role", None) not in ANALYTICS_READ_ROLES:
        raise HTTPException(403, "当前身份没有经营分析查看权限")
    configured = False
    period = _period_metadata(scope, "日期待确认")
    try:
        configured = await snapshots.has_configured_blacklake(factory_id)
        if not configured:
            if was_blacklake or source_pending:
                return Answer(scope, period, "本厂当前未启用黑湖生产来源。请新开分析查询当前业务数据。", "unavailable")
            return None
        scope = {**scope, "configuredExternalSource": "blacklake"}
        if not was_blacklake and scope.pop("analysis_subject", None):
            require_subject = True
        if not metric:
            message = "本次对话沿用黑湖生产范围，可查询产量、工单或成本。查看其他业务数据请新开分析。"
            return Answer(scope, period, message, "clarification", period_error=pending_period,
                          subject_pending=require_subject)
        try:
            if scope_error:
                raise ValueError(scope_error)
            period_question = metric_question if source_pending and retry else request.question
            scope, period, start, end = _period(request, scope, pending_period, period_question)
        except ValueError as exc:
            scope["blacklakePendingQuestion"] = metric_question
            return Answer(scope, period, f"{exc}。", "clarification", period_error=str(exc),
                          subject_pending=require_subject)
        if metric == "joint":
            return Answer(scope, period, "当前黑湖快照无法核实该联合关系。请分别查询黑湖产量、工单或成本。", "unavailable",
                          subject_pending=require_subject)
        if metric in {"production", "report", "yield"}:
            data = await snapshots.load_external_production(factory_id, start, end, configured_source=True)
            rows = data.rows if data else []
            collected = data.collected_at if data else None
            stale = bool(data and data.stale)
        else:
            from smartbi.api.factory_production_gold import _can_view_cost, process_secret
            if not _can_view_cost(getattr(http_request.state, "role", None)):
                return Answer(scope, period, "来源：黑湖。当前身份没有黑湖工单成本查看权限。", "unavailable")
            access = await process_secret.resolve_cost_scope(http_request, factory_id, [])
            if not access.is_full:
                return Answer(scope, period, "来源：黑湖。当前成本授权未覆盖全部黑湖工单。", "unavailable")
            data = await snapshots.load_external_cost(factory_id, start, end, configured_source=True)
            rows = data.work_orders if data else []
            collected = data.snapshots.get("project_cost") if data else None
            stale = bool(collected and datetime.now(timezone.utc) - collected > timedelta(hours=36))

        products = _products(rows)
        explicit = request.analysis_subject
        subject, error = conversation.resolve_subject(request.question, products, explicit)
        if not subject and not error and scope.get("analysis_subject"):
            explicit = scope["analysis_subject"]
            subject, error = conversation.resolve_subject(request.question, products, explicit)
        if require_subject and not subject and not error:
            error = "请先明确上一轮所需的产品"
        explicit_code = blacklake_ask.explicit_code(request.question)
        absent_code = bool(error == "问题中的产品不在当前工厂授权数据目录中" and not explicit and explicit_code)
        if error and (rows or require_subject) and not absent_code and not explicit:
            scope["blacklakePendingQuestion"] = metric_question
            if error == "问题中的产品不在当前工厂授权数据目录中":
                error = "所选期间的黑湖快照中无法核实该产品，请确认产品名称或 SKU"
            return Answer(scope, period, error + "。" + _provenance(collected, stale), "clarification", products,
                          subject_pending=True)
        scope.pop("blacklakePendingQuestion", None)
        selected = next((item for item in products if item["id"] == subject), None)
        if selected:
            rows = [row for row in rows if row["product_code"] == selected["sku"]]
            scope["analysis_subject"] = subject
        elif error:
            rows = []
            if explicit:
                scope["analysis_subject"] = explicit

        charts, catalog = [], []
        if metric == "production":
            result = _production_answer(rows, metric_question)
        elif metric == "report":
            product_code = selected["sku"] if selected else explicit_code
            result, charts, catalog = _report_answer(metric_question, scope, period, data, rows, product_code)
        elif metric == "cost":
            result = _cost_answer(rows, metric_question)
        elif metric == "yield":
            result = snapshots.UNAVAILABLE_MESSAGE + "出成率。"
        else:
            count = len({row["work_order_code"] for row in rows})
            result = f"按工单成本日期统计，共 {count} 单。" if count else None
        label = selected["label"] if selected else None
        text = f"{period['label']}{f' · {label}' if label else ''}：" if metric != "report" or not result else ""
        missing = "期间没有可用于回答本问题的黑湖记录。"
        if metric == "cost" and rows and re.search(r"工单总成本.*趋势|每日.*工单总成本", metric_question):
            dataset = blacklake_cost.dataset_for(rows, collected)
            candidates, _ = engine.build([dataset], SimpleNamespace(**scope), True)
            catalog = candidates
            charts = [item for item in candidates if item["analysis"]["familyId"] == "blacklake-cost.work-order-total.trend"]
            facts = conversation.facts_for(charts)
            result = f"趋势内工单总成本合计 {facts[0]['value']} 元（排除负成本日期，不含制费）。" if facts else None
        return Answer(scope, period, text + (result or missing) + _provenance(collected, stale),
                      "answered" if result else "unavailable", products, label, charts=charts, catalog_charts=catalog)
    except ValueError as exc:
        return Answer(scope, period, f"{exc}。", "clarification")
    except Exception:
        logger.warning("Configured external production question unavailable for %s", factory_id, exc_info=True)
        detail = "黑湖快照读取失败，请重试。" if configured else "暂时无法核实本厂生产数据来源，请重试。"
        if not configured and not was_blacklake:
            scope = {**scope, "configuredExternalSource": "unverified"}
        scope["blacklakePendingQuestion"] = metric_question
        return Answer(scope, period, detail, "unavailable",
                      source_label=snapshots.SOURCE_LABEL if configured else "生产来源待核实",
                      period_error=pending_period, subject_pending=require_subject)
