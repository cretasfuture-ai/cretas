"""Resolve factory production questions against the configured Blacklake feed."""
from collections import defaultdict
from calendar import monthrange
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from functools import partial
import logging
import re
from types import SimpleNamespace

from common.ai_output_language import request_ai_locale
from smartbi.services import external_production as snapshots
from . import blacklake_ask, blacklake_cost, blacklake_production, blacklake_yield, configured_source, conversation, engine, native_period, relative_period
from .sources import dates


logger = logging.getLogger(__name__)
_LAST_WEEK = relative_period.LAST_WEEK
_THIS_WEEK = relative_period.THIS_WEEK
_DAYS = re.compile("|".join([*sorted(_LAST_WEEK | _THIS_WEEK), "今天", "昨天", "昨日", "前天"]))
_ISO_DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b", re.ASCII)
_UNSUPPORTED_DATE = re.compile(r"\d+\s*日|上上周|下周|下星期|下个月|下月|\d+\s*周|周[一二三四五六日天]|(?:近|过去)\S*(?:天|周)")
_ROLLING_WEEK = re.compile(r"(?:最近|近|过去)\s*[7七]\s*天")
_FOREIGN_TOTAL_WORDS = (
    r"(?:(?:what was (?:the )?|show(?: me)? (?:the )?|qual è stata la |mostra la )?"
    r"(?:production|output|produzione)|how much (?:did we produce|was produced)"
    r"|quant[ao] (?:abbiamo prodotto|è stat[ao] prodott[ao]))"
)
_FOREIGN_TOTAL = re.compile(_FOREIGN_TOTAL_WORDS + r"(?:\s+(.+))?", re.I)
_FOREIGN_DATED_TOTAL = re.compile(r"(.+?)(?:\s*,\s*|\s+)" + _FOREIGN_TOTAL_WORDS, re.I)
_FOREIGN_TIME = re.compile(
    r"\b(?:days?|weeks?|months?|years?|quarters?|fortnights?|today|yesterday|ago|recently|"
    r"giorn[io]|settiman[ae]|mes[ei]|ann[io]|trimestr[ei]|oggi|ieri|fa|recentemente)\b", re.I,
)
_FOREIGN_TIME_START = re.compile(
    r"(?:\d|(?:for|in|over|during|from|between|the|last|past|previous|this|next|today|yesterday|recently|one|two|three|"
    r"di|del|la|il|le|dell[aeo]|dal|degli|negli|nei|nella|questa|questo|mese|settimana|scors[aoei]|prossim[aoei]|ultim[io]|oggi|ieri|"
    r"recentemente|due|tre)\b)", re.I,
)
_FOREIGN_PERIOD_PREFIX = re.compile(
    r"^(?:(?:for|in|over|during|from) )?(?:the |di |del |dal |degli |negli |nei |della |nella |la |il )?", re.I,
)
_FOREIGN_DATE_PREFIX = re.compile(r"^(?:on the date|as of|in data|on|al) ", re.I)
_FOREIGN_ISO_RANGE = re.compile(r"\d{4}-\d{2}-\d{2}(?:\s+(?:to|al)\s+\d{4}-\d{2}-\d{2})?")
_FOREIGN_MONTHS = {"本月", "上月"}
_ITALIAN_QUESTION = re.compile(
    r"\b(?:produzione|quant[aoe]|mostra(?:mi|re)?|puoi|favore|nostr[oaie]|totale|vendite|fatturato|"
    r"entrate|uscite|magazzino|acquist[oi]|spedizioni|cost[oi]|giacenz[ae]|"
    r"oggi|ieri|domani|giorn[io]|settiman[ae]|mes[ei]|ann[io]|trimestr[ei]|ultim[oaie]|scors[oaie]|"
    r"resa|riepilogo|finora|gennaio|febbraio|marzo|aprile|maggio|giugno|luglio|agosto|settembre|ottobre|novembre|dicembre)\b", re.I,
)
_ENGLISH_QUESTION = re.compile(
    r"\b(?:what|how|show|please|production|output|sales|stocks?|inventory|inbound|outbound|purchases?|shipments?|"
    r"costs?|today|yesterday|tomorrow|days?|weeks?|months?|years?)\b", re.I,
)


def _question_locale(question: str, fallback: str) -> str:
    if re.search(r"[\u3400-\u9fff]", question):
        return "zh-CN"
    if _ITALIAN_QUESTION.search(question):
        return "it-IT"
    if _ENGLISH_QUESTION.search(question):
        return "en-US"
    return fallback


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


def _foreign_production_period(question: str) -> str | None:
    sentence = " ".join(question.strip().rstrip("?! .").split())
    match = _FOREIGN_TOTAL.fullmatch(sentence)
    if match:
        suffix = match[1] or ""
        # Detect written dates before classifying the connector. An unknown
        # connector must reach clarification, or the generic planner can read all history.
        if not suffix or blacklake_ask.has_written_date(suffix) or (
            _FOREIGN_TIME_START.match(suffix) and _FOREIGN_TIME.search(suffix)
        ):
            return suffix
    match = _FOREIGN_DATED_TOTAL.fullmatch(sentence)
    if match and blacklake_ask.has_written_date(match[1]):
        return match[1]
    return None


def _period_metadata(scope: dict, label: str, start: date | None = None, end: date | None = None) -> dict:
    return {
        "label": label, "year": scope["year"], "periodType": scope["period_type"],
        "startMonth": scope["start_month"], "endMonth": scope["end_month"],
        "startDate": start.isoformat() if start else None, "endDate": end.isoformat() if end else None,
    }


def _period(
    request, scope: dict, pending_period: str | None, question: str, tr, *,
    production: bool = False, today: date | None = None,
) -> tuple[dict, dict, date | None, date | None]:
    choose_period = tr("请明确一个日期范围", "Please specify one date range", "Indica un solo intervallo di date")
    foreign = _foreign_production_period(question) if production else None
    if production and foreign is None and pending_period and (
        _FOREIGN_TIME.search(question) or (question.isascii() and blacklake_ask.has_written_date(question))
    ):
        foreign = " ".join(question.strip().rstrip("?! .").split())
    recent_days = []
    foreign_month = False
    if foreign:
        phrase = _FOREIGN_DATE_PREFIX.sub("", foreign) if blacklake_ask.has_written_date(foreign) else foreign
        phrase = _FOREIGN_PERIOD_PREFIX.sub("", phrase)
        token = relative_period.FOREIGN_PERIOD_WORDS.get(phrase.lower())
        recent = relative_period.FOREIGN_RECENT.fullmatch(phrase)
        foreign_month = token in _FOREIGN_MONTHS
        if token and (_DAYS.fullmatch(token) or foreign_month):
            question = token
        elif recent:
            recent_days = [int(recent[1] or recent[2])]
            question = ""
        elif _FOREIGN_ISO_RANGE.fullmatch(phrase.lower()):
            question = phrase
        else:
            raise ValueError(tr(
                "请改用上周、本周、过去7天或 YYYY-MM-DD 日期范围提问",
                "Please use last week, this week, the past 7 days or a YYYY-MM-DD date range",
                "Usa la settimana scorsa, questa settimana, gli ultimi 7 giorni o un intervallo di date YYYY-MM-DD",
            ))
    chinese_ranges = list(blacklake_ask.CHINESE_EXACT_DAY_RANGE.finditer(question))
    remaining = blacklake_ask.CHINESE_EXACT_DAY_RANGE.sub(" ", question)
    if production:
        recent_days.extend(7 for _ in _ROLLING_WEEK.finditer(remaining))
        remaining = _ROLLING_WEEK.sub(" ", remaining)
    if _UNSUPPORTED_DATE.search(remaining) or blacklake_ask.has_day_range(_ISO_DATE.sub(" ", remaining)):
        raise ValueError(tr("请用上周、本周或 YYYY-MM-DD 日期范围提问",
                            "Ask about last week, this week or a YYYY-MM-DD date range",
                            "Indica la settimana scorsa, questa settimana o un intervallo di date YYYY-MM-DD"))
    requested_today = today
    today = today or snapshots.business_today()
    short = _DAYS.findall(remaining)
    iso = _ISO_DATE.findall(remaining)
    natural_scope, error = conversation.resolve_period(remaining, scope, today=requested_today)
    if error:
        raise ValueError(tr(error, choose_period, choose_period))
    day_periods = len(short) + len(chinese_ranges) + bool(iso) + len(recent_days)
    native_window = None
    if not day_periods and natural_scope == scope and not foreign_month:
        native_scope, native_error = native_period.resolve(remaining, scope, today=today)
        if not native_error and native_period.has_token(remaining):
            native_window = native_period.window_of(native_scope)
    if day_periods > 1 or len(iso) > 2 or (day_periods and natural_scope != scope):
        raise ValueError(tr("问题包含多个期间，请明确一个日期范围",
                            f"The question includes multiple periods. {choose_period}",
                            f"La domanda include più periodi. {choose_period}"))
    explicit = request.period_type is not None or any(
        value is not None for value in (request.year, request.start_month, request.end_month)
    )
    if pending_period and not (day_periods or native_window or explicit or foreign_month or natural_scope != scope):
        raise ValueError(choose_period)
    if iso or chinese_ranges:
        try:
            if chinese_ranges:
                match = chinese_ranges[0]
                start_year = int(match["start_year"] or match["end_year"] or scope["year"])
                end_year = int(match["end_year"] or start_year)
                start = date(start_year, int(match["start_month"]), int(match["start_day"]))
                end = date(end_year, int(match["end_month"]), int(match["end_day"]))
            else:
                start, end = date.fromisoformat(iso[0]), date.fromisoformat(iso[-1])
        except ValueError as exc:
            raise ValueError(tr("日期无效，请输入实际存在的 YYYY-MM-DD 日期",
                                "The date is invalid. Enter a valid date in YYYY-MM-DD format",
                                "La data non è valida. Inserisci una data valida nel formato YYYY-MM-DD")) from exc
    elif recent_days:
        try:
            start, end = relative_period.rolling_day_bounds(recent_days[0], today)
        except ValueError as exc:
            raise ValueError(tr("近期范围需在 1 至 366 天之间", "Use a range of 1 to 366 days",
                                "Indica un intervallo da 1 a 366 giorni")) from exc
    elif short:
        token = short[0]
        if token in _LAST_WEEK or token in _THIS_WEEK:
            start, end = relative_period.week_bounds(token, today)
        else:
            start = end = today - timedelta(days={"今天": 0, "昨天": 1, "昨日": 1, "前天": 2}[token])
    elif native_window:
        start, end = native_window
    elif scope.get("blacklakeDates") and natural_scope == scope and not explicit and not foreign_month:
        start, end = (date.fromisoformat(value) for value in scope["blacklakeDates"])
    else:
        start, end = dates(SimpleNamespace(**natural_scope))

    if explicit and request.period_type != "all":
        explicit_start, explicit_end = dates(SimpleNamespace(**scope))
        if (start, end) != (explicit_start, explicit_end) and (
            explicit_start is None or start is None or end is None or not explicit_start <= start <= end <= explicit_end
        ):
            raise ValueError(tr("问题中的日期与所选期间不一致，请只指定一个期间",
                                f"The dates in the question differ from the selected period. {choose_period}",
                                f"Le date della domanda non coincidono con il periodo selezionato. {choose_period}"))
    if start and end and start > end:
        raise ValueError(tr("开始日期不能晚于结束日期", "The start date must be on or before the end date",
                            "La data di inizio deve precedere o coincidere con la data di fine"))
    resolved = dict(natural_scope)
    resolved.pop("blacklakeDates", None)
    if start and end:
        resolved["blacklakeDates"] = [start.isoformat(), end.isoformat()]
        label = tr(f"{start} 至 {end}", f"{start} to {end}", f"Dal {start} al {end}")
    else:
        label = tr("全部历史", "All available records", "Tutte le registrazioni disponibili")
    period = _period_metadata(resolved, label, start, end)
    if (foreign is not None or recent_days or native_window) and start and end:
        if start.year == end.year:
            period.update(year=start.year, periodType="month_range", startMonth=start.month, endMonth=end.month)
        elif foreign is not None:
            period.update(year=start.year, periodType="date_range", startMonth=start.month, endMonth=end.month)
    return resolved, period, start, end


def _provenance(collected, stale: bool, tr) -> str:
    if not collected:
        return tr(" 来源：黑湖，快照尚未同步。", " Source: Blacklake. The snapshot has not synced yet.",
                  " Fonte: Blacklake. Lo snapshot non è ancora stato sincronizzato.")
    freshness = tr("数据未更新 · ", "Data is out of date · ", "Dati non aggiornati · ") if stale else ""
    timestamp = snapshots.collected_label(collected, timezone_label=tr("北京时间", "Beijing time", "ora di Pechino"))
    return tr(f" 来源：黑湖 · {freshness}采集于 {timestamp}。",
              f" Source: Blacklake · {freshness}Collected at {timestamp}.",
              f" Fonte: Blacklake · {freshness}Rilevazione del {timestamp}.")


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


def production_totals(rows, tr, *, stages: bool, by_product: bool = False, unit_scope: str = "", metric: str = "good",
                      localized_period=None, locale="zh-CN") -> str | None:
    """Totals per (stage, product, unit). Structured entry for callers that already know the metric (B476)."""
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
        label = ((row["process_name"] or "") if stages else "", (product or "") if by_product else "")
        total = totals[label, unit]
        total[0] += row["good_qty"]
        total[1] += row["defect_qty"]
    if not totals:
        return None
    if len(totals) > 100:
        raise ValueError("产品和单位分组超过100项，请缩小日期或指定产品")
    values = []
    for ((stage, product), unit), (good, defects) in sorted(totals.items()):
        if stage in blacklake_ask.STAGE_LABELS:
            stage = tr(*blacklake_ask.STAGE_LABELS[stage])
        label = " / ".join(filter(None, (stage, product)))
        if metric == "defect_rate":
            rate = snapshots.defect_rate(good, defects)
            value = f"{rate:.2f}%" if rate is not None else tr("无记录", "no records", "nessuna registrazione")
            label = tr(f"{label}（{unit}）", f"{label} ({unit})", f"{label} ({unit})")
        else:
            amount = defects if metric == "defects" else good
            display_unit = unit
            if localized_period and locale != "zh-CN":
                display_unit = "kg" if unit.casefold() == "kg" else blacklake_ask.unit_label(unit, locale, amount == 1)
            number = f"{amount.normalize():f}"
            if localized_period and locale == "it-IT":
                number = number.replace(".", ",")
            value = f"{number} {display_unit}"
        values.append(f"{label} {value}".strip())
    if localized_period and locale != "zh-CN":
        start, end = localized_period["startDate"], localized_period["endDate"]
        quantities = ", ".join(values)
        period_en, period_it = ("across all available records", "in tutte le registrazioni disponibili")
        if start and start == end:
            period_en, period_it = f"on {start}", f"il {start}"
        elif start and end:
            period_en, period_it = f"from {start} to {end}", f"dal {start} al {end}"
        return tr("", f"Finished goods received: {quantities} of good product {period_en}.",
                  f"Prodotti finiti conformi ricevuti: {quantities} {period_it}.")
    metric_label = tr(*blacklake_ask.METRIC_LABELS[metric])
    heading = tr(f"按工序分别统计{metric_label}", f"{metric_label.capitalize()} by production stage",
                 f"{metric_label.capitalize()} per fase di produzione") if stages else tr(
        f"成品入库{metric_label}", f"{metric_label.capitalize()} at finished goods receipt",
        f"{metric_label.capitalize()} al carico dei prodotti finiti")
    return heading + tr("：", ": ", ": ") + tr("；", "; ", "; ").join(values) + tr("。", ".", ".")


def _cost_answer(rows, metric: str, tr) -> str | None:
    if not rows:
        return None
    currency = tr("元", "CNY", "CNY")
    if metric == "unit_cost":
        groups = defaultdict(list)
        for row in rows:
            if row["output_unit"] and (row["output_qty"] or 0) > 0 and (row["unit_cost"] or 0) > 0:
                if (row["material_cost"] or 0) >= 0 and (row["total_cost"] or 0) >= 0:
                    groups[row["output_unit"]].append((row["output_qty"], row["unit_cost"]))
        if not groups:
            return None
        values = [f"{sum(qty * cost for qty, cost in entries) / sum(qty for qty, _ in entries):.4f} {currency}/{unit}"
                  for unit, entries in sorted(groups.items())]
        amounts = tr("；", "; ", "; ").join(values)
        return tr(f"工单加权单位成本：{amounts}。按黑湖上报单价和工单产出量加权，"
                  "排除负材料或负总成本、缺少正单价或有效产出量的工单，不含制费。",
                  f"Weighted work order unit cost: {amounts}. The calculation uses unit costs and output quantities "
                  "reported by Blacklake. It excludes manufacturing overhead and work orders with negative material "
                  "or total costs, missing positive unit costs or invalid output quantities.",
                  f"Costo unitario ponderato degli ordini di produzione: {amounts}. Il calcolo usa i costi unitari e le "
                  "quantità prodotte registrate in Blacklake. Esclude le spese generali di produzione e gli ordini con costi "
                  "dei materiali o costi totali negativi, senza un costo unitario positivo o con quantità prodotte non valide.")
    column = "total_cost" if metric == "total_cost_trend" else metric
    values = [row[column] for row in rows if row[column] is not None]
    if not values:
        return None
    label = tr(*{
        "material_cost": ("材料成本", "Material cost", "Costo dei materiali"),
        "labor_cost": ("人工成本", "Labor cost", "Costo della manodopera"),
        "total_cost": ("工单总成本", "Total work order cost", "Costo totale degli ordini di produzione"),
    }[column])
    total = f"{label} {sum(values):.2f} {currency}"
    return tr(f"{total}（按有记录的工单计算净额，计入负金额，不含制费）。",
              f"{total} (net of recorded negative amounts, excluding manufacturing overhead).",
              f"{total} (al netto degli importi negativi registrati, spese generali di produzione escluse).")


def _report_answer(scope, period, snapshot, rows, product, locale, *, intent, overall=False, peak=False):
    start, end = scope.get("start_date"), scope.get("end_date")
    full_month = (start and end and start.year == end.year and start.month == end.month and start.day == 1
                  and end.day == monthrange(end.year, end.month)[1])
    label = blacklake_ask.period_name(period, locale, exact_dates=not full_month)
    stages = {row["process_name"] for row in rows}
    limited = blacklake_ask.limited_answer(intent, label, stages, product, locale)
    if limited or not rows:
        return limited, [], []
    dataset = blacklake_production.dataset_for(snapshot, rows)
    candidates, _ = engine.build([dataset], SimpleNamespace(**scope), False)
    selected_ids = set(intent.select(conversation.semantic_catalog(candidates)))
    selected = [row for row in candidates if row["id"] in selected_ids]
    result = blacklake_ask.render(intent, selected, candidates, label, locale, overall=overall, peak=peak)
    charts = selected if intent.kind != "compare" else []
    return result, charts, candidates


async def answer(
    request, http_request, factory_id: str, scope: dict, source: str, *, require_subject: bool = False,
    pending_period: str | None = None, scope_error: str | None = None,
) -> Answer | None:
    if source != "business":
        return None
    metric_question = request.question
    pending_question = scope.get("blacklakePendingQuestion", "")
    was_blacklake = scope.get("configuredExternalSource") == "blacklake"
    source_pending = scope.get("configuredExternalSource") == "unverified"
    from fastapi import HTTPException
    from smartbi_compat._rbac_role import ANALYTICS_READ_ROLES

    locale = request_ai_locale(http_request)
    tr = partial(blacklake_ask.localized_text, locale)
    respond = partial(Answer, source_label=tr(snapshots.SOURCE_LABEL, "Blacklake", "Blacklake"))
    stop = tr("。", ".", ".")
    period = _period_metadata(scope, tr("日期待确认", "Dates to confirm", "Date da confermare"))
    try:
        configured = await configured_source.is_blacklake(http_request, factory_id)
    except Exception:
        logger.warning("Could not verify production source for %s", factory_id, exc_info=True)
        detail = tr("暂时无法核实本厂生产数据来源，请重试。", "Could not verify this factory's production source. Please try again.",
                    "Al momento non è possibile verificare la fonte dei dati di produzione della fabbrica. Riprova.")
        retry_scope = {**scope, "blacklakePendingQuestion": pending_question or metric_question}
        if not was_blacklake:
            retry_scope["configuredExternalSource"] = "unverified"
        return respond(retry_scope, period, detail, "unavailable",
                       source_label=tr("生产来源待核实", "Production source unverified", "Fonte di produzione da verificare"),
                       period_error=pending_period, subject_pending=require_subject)
    if not configured:
        if was_blacklake or source_pending:
            message = tr("本厂当前未启用黑湖生产来源。请新开分析查询当前业务数据。",
                         "This factory does not currently use Blacklake as a production source. Start a new analysis to see current business data.",
                         "Questa fabbrica attualmente non usa Blacklake come fonte di produzione. Avvia una nuova analisi per vedere i dati aziendali correnti.")
            return respond(scope, period, message, "unavailable")
        return None

    if getattr(http_request.state, "role", None) not in ANALYTICS_READ_ROLES:
        raise HTTPException(403, tr("当前身份没有经营分析查看权限", "Your role does not have access to business analytics",
                                    "Il tuo ruolo non consente l'accesso all'analisi aziendale"))
    from . import blacklake_decision, blacklake_metric

    scope = {**scope, "configuredExternalSource": "blacklake"}
    if not was_blacklake and scope.pop("analysis_subject", None):
        require_subject = True
    explicit = any(value is not None for value in (request.year, request.period_type,
                                                    request.start_month, request.end_month))
    chosen_start, chosen_end = dates(SimpleNamespace(**scope))
    try:
        plan = await blacklake_decision.decide(
            request.question, today=snapshots.business_today(),
            pending_question=pending_question, pending_period=bool(pending_period),
            selected_period=(chosen_start, chosen_end) if explicit and chosen_start else None,
        )
    except Exception:
        logger.warning("Blacklake question decision unavailable for %s", factory_id, exc_info=True)
        scope["blacklakePendingQuestion"] = pending_question or request.question
        return respond(scope, period, tr(
            "暂时无法回答黑湖问数，请稍后重试。", "Blacklake questions are temporarily unavailable. Please retry.",
            "Le domande su Blacklake sono temporaneamente non disponibili. Riprova.",
        ), "unavailable", period_error=pending_period, subject_pending=require_subject)
    metric = plan.metric
    if metric == "other" and not (was_blacklake or source_pending):
        return None
    if metric == "other":
        return respond(scope, period, tr(
            "本次对话沿用黑湖生产范围。查看其他业务数据请新开分析。",
            "Start a new analysis to ask about other business data.",
            "Avvia una nuova analisi per consultare altri dati aziendali.",
        ), "clarification", period_error=pending_period, subject_pending=require_subject)

    try:
        cost_metrics = {"orders", "total_cost", "material_cost", "labor_cost", "unit_cost", "total_cost_trend"}
        if metric in cost_metrics:
            from smartbi.api.factory_production_gold import _can_view_cost, process_secret
            if not _can_view_cost(getattr(http_request.state, "role", None)):
                message = tr("来源：黑湖。当前身份没有黑湖工单成本查看权限。",
                             "Source: Blacklake. Your role does not have access to work order costs.",
                             "Fonte: Blacklake. Il tuo ruolo non consente di consultare i costi degli ordini di produzione.")
                return respond(scope, period, message, "unavailable")
            access = await process_secret.resolve_cost_scope(http_request, factory_id, [])
            if not access.is_full:
                message = tr("来源：黑湖。当前成本授权未覆盖全部黑湖工单。",
                             "Source: Blacklake. Your cost access does not cover all work orders.",
                             "Fonte: Blacklake. L'accesso ai costi non copre tutti gli ordini di produzione.")
                return respond(scope, period, message, "unavailable")

        start, end = plan.start, plan.end
        missing_dates = not start and (
            native_period.calendar_spans(request.question)
            or native_period.unconsumed_period(request.question, (), bounded=False)
            or blacklake_ask.has_written_date(request.question)
        )
        if start is None and explicit and chosen_start and not plan.needs_period:
            start, end = chosen_start, chosen_end
        elif start is None and not pending_period:
            if scope.get("blacklakeDates"):
                start, end = (date.fromisoformat(value) for value in scope["blacklakeDates"])
            else:
                start, end = chosen_start, chosen_end
        conflict = bool(explicit and chosen_start and start and
                        not chosen_start <= start <= end <= chosen_end)
        if (scope_error or conflict or metric == "clarify" or plan.needs_period or missing_dates
                or (pending_period and not start)
                or start and (end - start).days + 1 > blacklake_metric.MAX_DAYS):
            wording = partial(blacklake_ask.localized_text, _question_locale(request.question, locale))
            message = wording(
                "请明确一个日期范围，例如上周、本月，或使用 YYYY-MM-DD 日期范围。",
                "Please use last week, this month, or one date range in YYYY-MM-DD format.",
                "Usa la settimana scorsa, questo mese o un intervallo di date YYYY-MM-DD.",
            )
            if conflict:
                message = wording(
                    "问题中的日期与所选期间不一致，请只指定一个期间。",
                    "The dates in the question differ from the selected period. Please specify one range.",
                    "Le date della domanda non coincidono con il periodo selezionato. Indica un solo intervallo.",
                )
            if plan.period_issue and plan.period_issue in request.question:
                message += wording(
                    f"未识别的期间「{plan.period_issue}」。", f' Unrecognized period “{plan.period_issue}”.',
                    f" Periodo non riconosciuto «{plan.period_issue}».",
                )
            scope["blacklakePendingQuestion"] = pending_question or request.question
            return respond(scope, {**period, "periodType": None}, message, "clarification", period_error=message,
                           subject_pending=require_subject)
        if start:
            scope["blacklakeDates"] = [start.isoformat(), end.isoformat()]
        else:
            scope.pop("blacklakeDates", None)
        period = blacklake_metric._period(start, end, tr)
        if metric == "joint":
            message = tr("当前黑湖快照无法核实该联合关系。请分别查询黑湖产量、工单或成本。",
                         "The Blacklake snapshot cannot verify this relationship. Query production quantities, work orders or costs separately.",
                         "Lo snapshot di Blacklake non consente di verificare questa relazione. Consulta separatamente quantità prodotte, ordini di produzione o costi.")
            return respond(scope, period, message, "unavailable", subject_pending=require_subject)
        if metric == "yield":
            reading = await blacklake_yield.read(http_request, factory_id, start, end, configured_source=True)
            if not isinstance(reading, dict):
                outcome = blacklake_metric.answer_yield(plan.scope, reading, period, locale)
                return respond(scope, period, outcome.text, "unavailable", subject_pending=require_subject)
            rows = [{"product_code": record["productCode"], "product_name": record["productName"]}
                    for record in reading["products"]]
            collected, stale = blacklake_yield.collected_at(reading), reading["stale"]
        elif metric not in cost_metrics:
            data = await snapshots.load_external_production(factory_id, start, end, configured_source=True)
            rows = data.rows if data else []
            collected = data.collected_at if data else None
            stale = bool(data and data.stale)
        else:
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
                message = tr("所选期间的黑湖快照中无法核实该产品，请确认产品名称或 SKU。",
                             "The Blacklake snapshot for this period could not verify the product. Confirm its name or SKU.",
                             "Lo snapshot di Blacklake per questo periodo non consente di verificare il prodotto. Conferma il nome o lo SKU.")
            else:
                message = tr(error + stop, "Select one authorized product by name or SKU.",
                             "Seleziona un solo prodotto autorizzato per nome o SKU.")
            return respond(scope, period, message + _provenance(collected, stale, tr), "clarification", products,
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
        result = unanswered = None
        shared_answer = None
        if metric in {"good", "defects", "defect_rate"}:
            query = blacklake_metric.MetricQuery(metric, start, end, plan.scope, plan.unit)
            shared_answer, charts, catalog = blacklake_metric.answer_production(
                query, data, rows, locale, view=plan.view, product=selected["sku"] if selected else explicit_code)
        elif metric == "yield":
            if (selected or not error and not explicit_code) and blacklake_yield.names_another_product(
                    reading, request.question, selected):
                scope["blacklakePendingQuestion"] = metric_question
                return respond(scope, period, blacklake_yield.name_product_text(locale)
                               + _provenance(collected, stale, tr), "clarification", products, subject_pending=True)
            if not selected and (error or explicit_code):
                unanswered = blacklake_yield.no_product_text(
                    blacklake_ask.period_name(period, locale, exact_dates=True), locale)
            else:
                shared_answer = blacklake_metric.answer_yield(plan.scope, reading, period, locale, product=selected)
        elif metric == "receipt_unit_cost":
            result = blacklake_ask.limited_answer(blacklake_ask.ReportQuestion("cost"),
                                                 blacklake_ask.period_name(period, locale), set(), None, locale)
        elif metric in cost_metrics - {"orders"}:
            result = _cost_answer(rows, metric, tr)
        elif metric == "stage_yield":
            # Per-stage yield or "input quantity" wording: only whole work orders have a yield.
            result = blacklake_yield.by_stage_text(locale)
        else:
            count = len({row["work_order_code"] for row in rows})
            result = tr(f"按工单成本日期统计，共 {count} 单。",
                        f"Work orders counted by cost date: {count}.",
                        f"Ordini di produzione conteggiati per data di costo: {count}.") if count else None
        label = selected["label"] if selected else None
        prefix = f"{period['label']}{f' · {label}' if label else ''}" + tr("：", ": ", ": ")
        if shared_answer:
            return respond(scope, period, shared_answer.text,
                           "answered" if shared_answer.status == "answered" else "unavailable",
                           products, label, charts=charts, catalog_charts=catalog)
        missing = unanswered or tr("期间没有可用于回答本问题的黑湖记录。",
                                   "Blacklake has no records that can answer this question for the selected period.",
                                   "Blacklake non dispone di registrazioni per rispondere a questa domanda nel periodo selezionato.")
        if metric in {"yield", "stage_yield", "receipt_unit_cost"}:
            prefix = ""
        if metric == "total_cost_trend" and rows:
            dataset = blacklake_cost.dataset_for(rows, collected)
            candidates, _ = engine.build([dataset], SimpleNamespace(**blacklake_metric._engine_scope(start, end)), True)
            catalog = candidates
            charts = [item for item in candidates if item["analysis"]["familyId"] == "blacklake-cost.work-order-total.trend"]
            facts = conversation.facts_for(charts)
            amount = facts[0]["value"] if facts else None
            result = tr(
                f"趋势内工单总成本合计 {amount} 元（排除负成本日期，不含制费）。",
                f"Total work order cost in the trend: {amount} CNY (excluding dates with negative costs and manufacturing overhead).",
                f"Costo totale degli ordini di produzione nella serie: {amount} CNY (escluse le date con costi negativi e le spese generali di produzione).",
            ) if amount is not None else None
        return respond(scope, period, prefix + (result or missing) + _provenance(collected, stale, tr),
                       "answered" if result else "unavailable", products, label, charts=charts, catalog_charts=catalog)
    except ValueError as exc:
        message = tr(f"{exc}。", "Choose a shorter date range or specify a single product.",
                     "Scegli un intervallo di date più breve o specifica un solo prodotto.")
        return respond(scope, period, message, "clarification")
    except Exception:
        logger.warning("Configured external production question unavailable for %s", factory_id, exc_info=True)
        detail = tr("黑湖快照读取失败，请重试。", "Could not read the Blacklake snapshot. Please try again.",
                    "Impossibile leggere lo snapshot di Blacklake. Riprova.")
        scope["blacklakePendingQuestion"] = metric_question
        return respond(scope, period, detail, "unavailable", period_error=pending_period,
                       subject_pending=require_subject)
