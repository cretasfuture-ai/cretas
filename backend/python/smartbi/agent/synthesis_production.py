"""Quantity-only facts for factory comprehensive synthesis."""
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
import logging
import re

from fastapi import HTTPException
from common.smartbi_analysis_cache import fingerprint
from smartbi import config
from smartbi.gold.factory_production_etl import batch_yield_rate
from smartbi.services import external_production
from smartbi.services.factory_charts import blacklake_ask, sources
from smartbi.services.factory_charts.blacklake_ask import localized_text as localized
from smartbi.shared.retired_tenants import is_retired_tenant
from smartbi_compat.tenant import get_tenant_type
from smartbi_compat._rbac_role import ANALYTICS_READ_ROLES


NATIVE_SOURCE = "fact_production_batch"
BLACKLAKE_SOURCE = external_production.SOURCE_KEY
logger = logging.getLogger(__name__)
_PROCESS_RATE = re.compile(
    r"转化率|工序.{0,10}出成率|工序.{0,8}(?:排行|排名)|包装.{0,8}出成率"
    r"|\b(?:process|stage)\s+(?:conversion|yield|ranking)|\bconversion rate"
    r"|\b(?:conversione|resa|classifica)\s+(?:di|del|della|per)\s+(?:processo|fase)",
    re.I,
)


async def is_factory_synthesis(factory_id: str) -> bool:
    """Use the same persisted tenant discriminator as the analysis endpoints."""
    if is_retired_tenant(factory_id):
        return False
    try:
        pool = await config.get_cretas_pool()
        if pool is None:
            return False
        async with pool.acquire() as conn, conn.transaction(readonly=True):
            await conn.execute("SELECT set_config('app.factory_id', $1, true)", factory_id)
            tenant_type = await get_tenant_type(factory_id, conn)
    except ValueError:
        return False
    except Exception:
        logger.warning("Synthesis tenant classification unavailable", exc_info=True)
        return False
    return tenant_type.is_factory_tenant


def require_factory_analytics(request, locale):
    if getattr(request.state, "role", None) not in ANALYTICS_READ_ROLES:
        raise HTTPException(403, localized(
            locale, "当前身份没有经营分析查看权限",
            "Your role does not have access to business analytics.",
            "Il tuo ruolo non ha accesso all’analisi aziendale.",
        ))


async def production_source(factory_id):
    return BLACKLAKE_SOURCE if await external_production.has_configured_blacklake(factory_id) else NATIVE_SOURCE


@dataclass(frozen=True)
class ProductionRow:
    day: date
    key: str
    product_id: str | None
    product: str
    unit: str | None
    actual: Decimal | None
    good: Decimal | None
    defect: Decimal | None
    reports: int | None = None


@dataclass(frozen=True)
class ProductionSnapshot:
    source: str
    rows: tuple[ProductionRow, ...]
    collected_at: datetime | None = None
    version: str = ""
    has_stage_reports: bool = False
    empty_state: str = ""
    products: tuple[tuple[str, str], ...] = ()

    @property
    def blacklake(self):
        return self.source == BLACKLAKE_SOURCE

    @property
    def stale(self):
        return bool(self.collected_at and datetime.now(timezone.utc) - self.collected_at > timedelta(hours=36))


def _quantity(value):
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        return None
    return number if number.is_finite() and number >= 0 else None


async def _product_catalog(factory_id: str, source: str) -> tuple[tuple[str, str], ...]:
    """Read product identity independently of the selected quantity window."""
    if source == BLACKLAKE_SOURCE:
        sql = """
            SELECT DISTINCT ON (product_code) product_code AS id,
                   COALESCE(NULLIF(product_name, ''), product_code) AS name
            FROM fact_external_production_daily
            WHERE factory_id = $1 AND source_system = 'blacklake'
              AND process_name = $2 AND NULLIF(product_code, '') IS NOT NULL
            ORDER BY product_code, report_date DESC, product_name
        """
        params = (factory_id, external_production.FINISHED_PROCESS)
    else:
        sql = """
            SELECT DISTINCT ON (product_type_id) product_type_id AS id,
                   COALESCE(NULLIF(product_name, ''), product_type_id) AS name
            FROM fact_production_batch
            WHERE factory_id = $1 AND status = 'COMPLETED' AND NULLIF(product_type_id, '') IS NOT NULL
            ORDER BY product_type_id, stat_date DESC NULLS LAST, source_pk DESC
        """
        params = (factory_id,)
    records = await sources._tenant_rows(config.get_pg_pool, factory_id, sql, params)
    return tuple((row["id"], row["name"]) for row in records)


async def read_production(factory_id: str, window, source: str) -> ProductionSnapshot:
    start, end = window
    # Same configured-source selection as the Blacklake question path, even
    # when its current period is empty or the first snapshot has not synced.
    if source == BLACKLAKE_SOURCE:
        data = await external_production.load_external_production(
            factory_id, start, end, configured_source=True,
        )
        if data is None:
            return ProductionSnapshot(BLACKLAKE_SOURCE, ())
        rows = tuple(
            ProductionRow(
                row["report_date"], "", row["product_code"],
                row["product_name"] or row["product_code"] or "", row["unit"],
                None, _quantity(row["good_qty"]), _quantity(row["defect_qty"]),
                row["report_count"],
            )
            for row in data.rows if row["process_name"] == external_production.FINISHED_PROCESS
        )
        return ProductionSnapshot(
            BLACKLAKE_SOURCE, rows, data.collected_at,
            fingerprint([dict(row) for row in data.rows]), has_stage_reports=bool(data.rows),
            products=await _product_catalog(factory_id, source),
        )

    raw = await sources.load_completed_batch_rows(factory_id, start, end)
    if len(raw) > 10_000:
        raise ValueError("Completed-batch row limit exceeded")
    rows = tuple(
        ProductionRow(
            row["日期"], row["来源主键"], row["产品ID"], row["产品"], row["单位"],
            _quantity(row["产量"]), _quantity(row["良品数"]), _quantity(row["不良数"]),
        )
        for row in raw
    )
    empty_state = "" if rows else await _native_empty_state(factory_id, start, end)
    return ProductionSnapshot(
        NATIVE_SOURCE, rows, version=fingerprint((rows, empty_state)), empty_state=empty_state,
        products=await _product_catalog(factory_id, source),
    )


async def _native_empty_state(factory_id, start, end):
    """Classify absence with quantity-free, independently tenant-scoped probes."""
    bronze = await sources._tenant_rows(config.get_cretas_pool, factory_id, """
        SELECT EXISTS (
          SELECT 1 FROM production_batches
          WHERE factory_id = $1 AND deleted_at IS NULL AND is_trial IS NOT TRUE AND status = 'COMPLETED'
            AND (COALESCE(end_time, start_time)::date >= $2 OR $2::date IS NULL)
            AND (COALESCE(end_time, start_time)::date <= $3 OR $3::date IS NULL)
        ) AS completed, EXISTS (
          SELECT 1 FROM production_batches
          WHERE factory_id = $1 AND deleted_at IS NULL AND is_trial IS NOT TRUE
            AND status IN ('IN_PROGRESS', 'PRODUCING', 'PAUSED')
            AND start_time IS NOT NULL
            AND ($3::date IS NULL OR start_time < $3::date + INTERVAL '1 day')
            AND ($2::date IS NULL OR end_time IS NULL OR end_time >= $2::date)
        ) AS in_progress
    """, (factory_id, start, end))
    if bronze[0]["completed"]:
        return "unsynced"
    if bronze[0]["in_progress"]:
        return "in_progress"
    return "no_records"


def _sum(rows, field):
    values = [getattr(row, field) for row in rows]
    return None if None in values else sum(values)


def _display(value, locale):
    number = Decimal(str(value)).normalize()
    shown = format(number, ",f")
    return shown.translate(str.maketrans(".,", ",.")) if locale == "it-IT" else shown


def _grouped(rows, key):
    groups = defaultdict(list)
    for row in rows:
        groups[key(row)].append(row)
    return groups


def _name(value):
    value = value.translate(str.maketrans({"|": "¦", "*": "∗", "`": "´", "<": "‹", ">": "›",
                                          "\ue000": "", "\ue001": ""}))
    words = " ".join(value.split())
    return words if len(words) <= 36 else words[:35] + "…"


_TOPIC = (
    (r"客户|\bcustomers?\b|\bclient[ei]\b", ("客户", "customers", "clienti")),
    (r"应收|回款|\breceivables?\b|\bcrediti\b", ("应收与回款", "receivables", "crediti")),
    (r"成本|利润|毛利|\bcosts?\b|\bprofit\b|\bcost[oi]\b|\bmargin[ei]\b", ("成本和利润", "costs and profit", "costi e margini")),
    (r"库存|\bstock\b|\binventory\b|\bgiacenz[ae]\b", ("库存", "inventory", "giacenze")),
    (r"销售|营收|渠道|\bsales\b|\brevenue\b|\bvendit[ae]\b", ("销售", "sales", "vendite")),
)
_LABEL = re.compile(r"\ue000\d+\ue001")
_DISPLAY_DATE = re.compile(r"\d{4}-\d{2}-\d{2}(?: \d{2}:\d{2})?")
_NUMERIC = re.compile(r"(?<!\d)[-−]?\d+(?:[.,]\d+)*")
_EXPLICIT_SKU = re.compile(
    r"(?:\bsku|产品编码)(?:\s*[:：#]\s*|\s+)"
    r"(?=[a-z0-9_-]*[0-9_-])([a-z0-9][a-z0-9_-]*)(?![a-z0-9_-])",
    re.I | re.ASCII,
)


@dataclass(frozen=True)
class ProductionNarrative:
    template: str
    labels: dict[str, str]
    expected: tuple[Decimal, ...]
    date_window: tuple[date, date]

    @property
    def answer(self):
        return _LABEL.sub(lambda match: self.labels[match[0]], self.template)

    @property
    def prose(self):
        return _LABEL.sub("", self.template)


def grounded_quantities(prose, expected, locale):
    """Check every displayed quantity against the underlying, unformatted facts."""
    numbers = _NUMERIC.findall(_DISPLAY_DATE.sub("", prose))
    normalize = str.maketrans(",−", ".-", ".") if locale == "it-IT" else str.maketrans("−", "-", ",")
    try:
        parsed = tuple(Decimal(number.translate(normalize)) for number in numbers)
    except InvalidOperation:
        return False
    return parsed == expected


def _product_scope(products, question):
    from smartbi.services.factory_charts.conversation import resolve_subject

    sku = _EXPLICIT_SKU.search(question)
    if sku:
        matches = [code for code, _ in products if code.casefold() == sku[1].casefold()]
        if len(matches) == 1:
            return matches[0], None
        return None, "ambiguous" if matches else "unknown"
    subjects = [{"id": code, "label": name.casefold(), "sku": code.casefold()} for code, name in products]
    selected, error = resolve_subject(question.casefold(), subjects)
    if error and error != "问题中的产品不在当前工厂授权数据目录中":
        return None, "ambiguous"
    return selected, None


@dataclass(frozen=True)
class UnitSummary:
    unit: str
    totals: dict
    rate: Decimal | None
    ranked: tuple
    extremes: tuple


def _summarize(rows, blacklake):
    summaries = []
    amount_field = "good" if blacklake else "actual"
    fields = ("good", "defect", "reports") if blacklake else ("actual", "good", "defect")
    for unit, items in sorted(_grouped(rows, lambda row: row.unit or "").items()):
        if not unit.strip():
            continue
        totals = {field: _sum(items, field) for field in fields}
        rate = None if blacklake else batch_yield_rate(totals["good"], totals["actual"])
        if rate is not None:
            rate = Decimal(str(rate)).quantize(Decimal("0.1"))
        products = _grouped((row for row in items if row.product_id and row.product), lambda row: row.product_id)
        ranked = []
        for product, records in products.items():
            quantity = _sum(records, amount_field)
            if quantity is not None:
                name = records[0].product
                ranked.append((name, product, quantity))
        ranked.sort(key=lambda item: (-item[2], item[1]))
        days = [(day, _sum(records, amount_field)) for day, records in
                _grouped((row for row in items if row.day), lambda row: row.day).items()]
        days = sorted(((day, total) for day, total in days if total is not None),
                      key=lambda point: (point[1], point[0]))
        extremes = (days[-1], days[0]) if len(days) > 1 else tuple(days)
        summaries.append(UnitSummary(unit, totals, rate, tuple(ranked[:5]), extremes))
    return summaries


def production_answer(snapshot, question, window, locale):
    """Generate compact prose and verify every numeric field before inserting source labels."""
    def tr(zh, en, it):
        return localized(locale, zh, en, it)

    labels = {}
    lines = []

    def label(value):
        token = f"\ue000{len(labels)}\ue001"
        labels[token] = _name(value)
        return token

    def output(text):
        return _LABEL.sub(lambda match: labels[match[0]], text)

    def number(value):
        return _display(value, locale)

    def add(text, *values):
        lines.append((text, values))

    def product_label(name, product):
        return label(f"{name} · {product}" if snapshot.blacklake and name != product else name)

    observed = [row.day for row in snapshot.rows if row.day]
    fallback = external_production.business_today()
    guard_window = (window[0] or min(observed, default=fallback), window[1] or max(observed, default=fallback))
    start, end = guard_window
    span = tr(f"{start} 至 {end}", f"{start} to {end}", f"dal {start} al {end}")
    if window == (None, None):
        span = tr(f"全部历史（{span}）", f"All available records ({span})", f"Tutte le registrazioni disponibili ({span})") if observed else tr(
            "全部历史", "All available records", "Tutte le registrazioni disponibili",
        )
    topics = [tr(*names) for pattern, names in _TOPIC if re.search(pattern, question, re.I)]
    if topics:
        missing = ", ".join(topics)
        add(tr(f"本次只含生产产量（{span}），未涵盖{missing}。", f"This report covers production quantities ({span}). It omits {missing}.",
               f"Il riepilogo copre le quantità di produzione ({span}). Manca la parte su {missing}."))
    selected, error = _product_scope(snapshot.products, question)
    rows = tuple(row for row in snapshot.rows if selected is None or row.product_id == selected)
    summaries = _summarize(rows, snapshot.blacklake) if not error else []
    amount = "good" if snapshot.blacklake else "actual"
    measure = tr("成品入库良品量", "Good output received", "Quantità conforme in ingresso") if snapshot.blacklake else tr(
        "实际产量", "Actual production", "Produzione effettiva",
    )
    headings, headline_facts = [], []
    for summary in [unit for unit in summaries if unit.totals[amount] is not None][:2]:
        shown_unit = label(blacklake_ask.unit_label(summary.unit, locale))
        qty = summary.totals[amount]
        heading = f"{number(qty)} {shown_unit}"
        headline_facts.append(qty)
        if summary.ranked:
            name, sku, top = summary.ranked[0]
            item = product_label(name, sku)
            heading += tr(f"，产量最高 {item} {number(top)} {shown_unit}",
                          f", top product {item} {number(top)} {shown_unit}",
                          f", primo prodotto {item} {number(top)} {shown_unit}")
            headline_facts.append(top)
        headings.append(heading)
    if headings:
        add(f"{span} · {measure} " + " / ".join(headings) + ".", *headline_facts)
    elif not topics:
        add(f"{span} · " + tr("生产汇总。", "Production summary.", "Riepilogo di produzione."))

    if selected:
        name = product_label(dict(snapshot.products)[selected], selected)
        add(tr(f"仅统计 {name}。", f"Product scope: {name}.", f"Dati del prodotto {name}."))
        if not rows:
            add(tr("该产品本期没有记录。", "This product has no records for this period.",
                   "Il prodotto non ha registrazioni per questo periodo."))
    if error == "ambiguous":
        add(tr("产品名称对应多个授权产品，请选择明确的产品。",
               "More than one product matches. Specify one product name or code.",
               "Corrispondono più prodotti. Indica un solo nome o codice prodotto."))
    elif error:
        add(tr("该产品没有可确认的单列数据。请到工厂问数按产品名或编码核对。",
               "No separate figures were verified for the product. Check its name or code in factory Q&A.",
               "Dati separati del prodotto non verificati. Controlla nome o codice nella pagina delle domande."))
    if snapshot.blacklake and snapshot.collected_at:
        timestamp = external_production.collected_label(
            snapshot.collected_at, timezone_label=tr("北京时间", "Beijing time", "ora di Pechino"),
        )
        add(tr(f"黑湖成品入库快照采集于 {timestamp}。", f"Blacklake finished goods snapshot collected on {timestamp}.",
               f"Snapshot del carico Blacklake rilevato il {timestamp}."))
        if snapshot.stale:
            add(tr("快照数据未更新。", "The snapshot is out of date.", "Lo snapshot non è aggiornato."))
    if snapshot.blacklake and not snapshot.collected_at:
        add(tr("黑湖生产快照尚未同步。", "The Blacklake production snapshot has not synced.",
               "Lo snapshot di produzione Blacklake non è ancora sincronizzato."))
    elif not snapshot.rows and snapshot.has_stage_reports:
        add(tr("该期间有工序报工，但没有成品入库记录。", "This period has stage reports but no finished goods receipts.",
               "Nel periodo risultano registrazioni di fase, ma nessun carico di prodotti finiti."))
    elif not snapshot.rows and not selected and not error:
        messages = {
            "in_progress": tr("该期间没有已完成的生产批次，有在制批次。", "This period has batches in progress and no completed batches.",
                              "Nel periodo ci sono lotti in corso e nessun lotto completato."),
            "unsynced": tr("该期间有已完成批次，生产数据尚未同步到分析库。", "Completed batches exist in this period. Production data has not synced.",
                           "Nel periodo risultano lotti completati. I dati di produzione non sono ancora sincronizzati."),
        }
        fallback_message = (tr("该期间没有生产记录。", "There are no production records for this period.",
                               "Nessuna registrazione di produzione per questo periodo.") if snapshot.blacklake else
                            tr("该期间没有已完成的生产批次。", "There are no completed production batches for this period.",
                               "Nessun lotto di produzione completato per questo periodo."))
        add(messages.get(snapshot.empty_state, fallback_message))
    elif rows and not snapshot.blacklake and not error:
        count = len({row.key for row in rows})
        add(f"{tr('已完成批次数', 'Completed batches', 'Lotti completati')} {count}.", count)

    if snapshot.blacklake:
        add(tr("黑湖数据没有投入量，无法计算转化率。", "Blacklake has no input quantities, so the conversion rate cannot be calculated.",
               "Blacklake non riporta le quantità in ingresso, quindi il tasso di conversione non è calcolabile."))
    elif _PROCESS_RATE.search(question):
        add(tr("综合分析不含工序转化率和工序排名。可到工序投入产出页查看。",
               "This summary covers batches. See the Process Input and Output page for stage conversion rates and rankings.",
               "Il riepilogo riguarda i lotti. Consulta la pagina degli ingressi e delle uscite per tassi e classifiche delle fasi."))
    if any(not (row.unit or "").strip() for row in rows) and not error:
        add(tr("部分记录缺少计量单位，其数量未汇总。", "Some records lack a unit and their quantities are excluded.",
               "Le quantità prive di unità di misura sono escluse."))

    for summary in summaries:
        unit = label(blacklake_ask.unit_label(summary.unit, locale))
        add(tr(f"计量单位 {unit}", f"Unit of measure {unit}", f"Unità di misura {unit}"))
        fields = {
            "actual": tr("实际产量", "Actual production", "Produzione effettiva"),
            "good": tr("良品量", "Good output", "Quantità conforme"),
            "defect": tr("不良量", "Rejected output", "Quantità non conforme"),
            "reports": tr("报工条数", "Production reports", "Registrazioni di produzione"),
        }
        for field, value in summary.totals.items():
            name = fields[field]
            if value is None:
                add(f"- {name} · {tr('记录不完整', 'incomplete records', 'registrazioni incomplete')}")
            else:
                suffix = "" if field == "reports" else f" {unit}"
                add(f"- {name} {number(value)}{suffix}", value)
        if summary.rate is not None:
            name = tr("批次出成率（良品÷实际产量）", "Batch yield (good output ÷ actual production)",
                      "Resa dei lotti (quantità conforme ÷ produzione effettiva)")
            rate_text = f"{summary.rate:.1f}"
            if locale == "it-IT":
                rate_text = rate_text.replace(".", ",")
            add(f"- {name} {rate_text}%", summary.rate)
        if summary.ranked:
            add(tr("- 产品排名（前 5）", "- Product ranking (top 5)", "- Classifica prodotti (primi 5)"), 5)
            for name, sku, qty in summary.ranked:
                add(f"  - {product_label(name, sku)} · {number(qty)} {unit}", qty)
        for index, (day, qty) in enumerate(summary.extremes):
            name = (tr("最高日", "Highest day", "Giorno con quantità massima") if index == 0
                    else tr("最低日", "Lowest day", "Giorno con quantità minima"))
            add(f"- {name} {day} · {number(qty)} {unit}", qty)

    detail = tr("可在工厂问数查看完整明细。", "See factory Q&A for the full details.", "Consulta la pagina delle domande per i dettagli.")
    retained = []
    length = len(detail) + 1
    for text, values in lines:
        length += len(output(text)) + 1
        if length > 1500:
            break
        retained.append((text, values))
    if rows or error:
        retained.append((detail, ()))
    prose = "\n".join(text for text, _ in retained)
    expected = tuple(Decimal(value) for _, values in retained for value in values)
    return ProductionNarrative(prose, labels, expected, guard_window)
