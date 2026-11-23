"""Quantity-only facts for factory comprehensive synthesis."""
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
import re

from common.smartbi_analysis_cache import fingerprint
from smartbi import config
from smartbi.gold.factory_production_etl import batch_yield_rate
from smartbi.services import external_production
from smartbi.services.factory_charts import blacklake_ask, native_period, sources
from smartbi.services.factory_charts.blacklake_ask import localized_text as localized
from smartbi.shared.retired_tenants import is_retired_tenant
from smartbi_compat.tenant import get_tenant_type


NATIVE_SOURCE = "fact_production_batch"
BLACKLAKE_SOURCE = external_production.SOURCE_KEY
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
    pool = await config.get_cretas_pool()
    if pool is None:
        return False
    async with pool.acquire() as conn, conn.transaction(readonly=True):
        await conn.execute("SELECT set_config('app.factory_id', $1, true)", factory_id)
        try:
            tenant_type = await get_tenant_type(factory_id, conn)
        except ValueError:
            return False
    return tenant_type.is_factory_tenant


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

    @property
    def blacklake(self):
        return self.source == BLACKLAKE_SOURCE


def _quantity(value):
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        return None
    return number if number.is_finite() and number >= 0 else None


async def read_production(factory_id: str, window: tuple[date, date]) -> ProductionSnapshot:
    start, end = window
    # Same configured-source selection as the Blacklake question path, even
    # when its current period is empty or the first snapshot has not synced.
    if await external_production.has_configured_blacklake(factory_id):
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
    return ProductionSnapshot(NATIVE_SOURCE, rows, version=fingerprint(rows))


def _sum(rows, field):
    values = [getattr(row, field) for row in rows]
    return None if None in values else sum(values)


def _display(value, locale):
    number = Decimal(str(value)).normalize()
    return format(number, "f").replace(".", ",") if locale == "it-IT" else format(number, ",f")


def _grouped(rows, key):
    groups = defaultdict(list)
    for row in rows:
        groups[key(row)].append(row)
    return groups


def _name(value: str) -> str:
    return " ".join(value.replace("|", "¦").split())


def production_labels(snapshot):
    """Exact business labels allowed to retain their source script."""
    return {_name(text) for row in snapshot.rows for text in (row.product or row.product_id, row.unit) if text}


def production_answer(snapshot, question, window, locale):
    """Return fixed text sections with their corresponding numerical facts."""
    def tr(zh, en, it):
        return localized(locale, zh, en, it)

    sections = [(native_period.opening(*window, locale), {})]
    if snapshot.blacklake and snapshot.collected_at:
        timestamp = external_production.collected_label(
            snapshot.collected_at, timezone_label=tr("上海时区", "Shanghai time", "ora di Shanghai"),
        )
        sections.append((tr(f"来源：黑湖 · 快照采集于 {timestamp}。",
                            f"Source: Blacklake. Snapshot collected on {timestamp}.",
                            f"Fonte: Blacklake. Snapshot rilevato il {timestamp}."), {}))
    if not snapshot.blacklake:
        sections.append((tr("统计口径：已完成生产批次。", "Scope: completed production batches.",
                            "Base di calcolo: lotti di produzione completati."), {}))
    if snapshot.blacklake and not snapshot.collected_at:
        sections.append((tr("黑湖生产快照尚未同步。", "The Blacklake production snapshot has not synced.",
                            "Lo snapshot di produzione Blacklake non è ancora sincronizzato."), {}))
    elif not snapshot.rows and snapshot.has_stage_reports:
        sections.append((tr("该期间有工序报工，但没有成品入库记录。",
                            "This period has stage reports but no finished goods receipts.",
                            "Nel periodo risultano registrazioni di fase, ma nessun carico di prodotti finiti."), {}))
    elif not snapshot.rows:
        sections.append((tr("该期间没有生产记录。", "There are no production records for this period.",
                            "Nessuna registrazione di produzione per questo periodo."), {}))
    else:
        if snapshot.blacklake:
            sections.append((tr("数量口径：成品入库。", "Quantity basis: finished goods receipts.",
                                "Base delle quantità: carico dei prodotti finiti."), {}))
        else:
            count_label = tr("已完成批次数", "Completed batches", "Lotti completati")
            count = len({row.key for row in snapshot.rows})
            sections.append((f"{count_label} {count}", {count_label: count}))
        sections.extend(_unit_sections(snapshot, locale, tr))

    if snapshot.blacklake:
        sections.append((tr("黑湖数据没有投入量，无法计算转化率。",
                            "Blacklake has no input quantities, so the conversion rate cannot be calculated.",
                            "Blacklake non riporta le quantità in ingresso, quindi il tasso di conversione non è calcolabile."), {}))
    elif _PROCESS_RATE.search(question):
        sections.append((tr("综合分析不含工序转化率和工序排名。可到工序投入产出页查看。",
                            "For process conversion rates and comparisons, see the Process Input and Output page.",
                            "Per i tassi di conversione e i confronti tra fasi, consulta la pagina degli ingressi e delle uscite di processo."), {}))
    return sections


def _unit_sections(snapshot, locale, tr):
    groups = _grouped(snapshot.rows, lambda row: row.unit)
    quantity_field = "good" if snapshot.blacklake else "actual"
    sections = []
    for unit, rows in sorted(groups.items(), key=lambda pair: pair[0] or ""):
        if not unit or not unit.strip():
            sections.append((tr("部分生产记录缺少计量单位，无法汇总其数量。",
                                "Some production records lack a unit and cannot be summed.",
                                "Alcune registrazioni sono prive di unità e non possono essere sommate."), {}))
            continue
        display_unit = blacklake_ask.unit_label(_name(unit), locale)
        lines = [tr(f"计量单位 {display_unit}", f"Unit of measure {display_unit}", f"Unità di misura {display_unit}")]
        facts = {}
        labels = {
            "actual": tr("实际产量", "Actual production", "Produzione effettiva"),
            "good": tr("良品量", "Good output", "Quantità conforme"),
            "defect": tr("不良量", "Rejected output", "Quantità non conforme"),
            "reports": tr("报工条数", "Production reports", "Registrazioni di produzione"),
        }
        fields = ("good", "defect", "reports") if snapshot.blacklake else ("actual", "good", "defect")
        totals = {field: _sum(rows, field) for field in fields}
        for field in fields:
            value = totals[field]
            label = labels[field]
            if value is None:
                lines.append(f"- {label} · {tr('记录不完整', 'incomplete records', 'registrazioni incomplete')}")
            else:
                facts[label] = float(value)
                suffix = "" if field == "reports" else f" {display_unit}"
                lines.append(f"- {label} {_display(value, locale)}{suffix}")
        if not snapshot.blacklake:
            rate = batch_yield_rate(totals["good"], totals["actual"])
            if rate is not None:
                label = tr("批次出成率（良品÷实际产量）", "Batch yield (good output ÷ actual production)",
                           "Resa dei lotti (quantità conforme ÷ produzione effettiva)")
                facts[label] = rate
                lines.append(f"- {label} {_display(rate, locale)}%")

        products = _grouped((row for row in rows if row.product_id), lambda row: row.product_id)
        ranked = [(product, _sum(items, quantity_field)) for product, items in products.items()]
        ranked = sorted(((product, value) for product, value in ranked if value is not None),
                        key=lambda item: (-item[1], item[0]))[:5]
        if ranked:
            ranking = tr("产品产量排名", "Product output ranking", "Classifica di produzione per prodotto")
            if snapshot.blacklake:
                ranking = tr("产品良品量排名", "Product ranking by good output", "Classifica per quantità conforme")
            lines.append(f"- {ranking}")
            for product, qty in ranked:
                name = _name(products[product][0].product or product)
                lines.append(f"  - {name} · {_display(qty, locale)} {display_unit}")
        days = _grouped(rows, lambda row: row.day)
        daily = [(day, _sum(days[day], quantity_field)) for day in sorted(days)]
        observed = [f"{day} · {_display(qty, locale)} {display_unit}" for day, qty in daily if qty is not None]
        if observed:
            trend = tr("按日产量", "Daily production", "Produzione giornaliera")
            if snapshot.blacklake:
                trend = tr("按日良品量", "Daily good output", "Quantità conforme giornaliera")
            lines.append(f"- {trend} · " + " / ".join(observed))
        sections.append(("\n".join(lines), facts))
    return sections
