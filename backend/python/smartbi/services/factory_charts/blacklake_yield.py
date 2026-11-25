"""Answer Blacklake yield questions from the same result the production-cost page shows.

The number comes straight from ``load_external_cost`` + ``external_cost_payload`` (the
``/external-cost`` endpoint's pair) and the same permission check. No second formula here.
"""
import calendar
from dataclasses import dataclass
from collections import Counter
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from functools import partial

from common.ai_output_language import DEFAULT_AI_LOCALE
from smartbi.services import external_production

from .blacklake_ask import localized_text

# Why a work order is left out of the yield (keys come from external_production._order_yield).
_REASONS = {
    "missing_issue": ("没有领料记录", "no material issue records", "nessuna registrazione di prelievo materiali"),
    "incompatible_units": ("产出或领料单位无法换算成同一重量单位",
                           "output or issued units cannot be converted to one weight unit",
                           "unità di produzione o prelievo non convertibili in un'unica unità di peso"),
    "missing_output": ("缺少产出量", "missing output quantity", "quantità prodotta mancante"),
    "snapshot_mismatch": ("领料与工单不是同一次快照采集",
                          "material issues and the work order come from different snapshots",
                          "prelievi materiali e ordine provengono da snapshot diversi"),
    "nonpositive_input": ("领料量为 0 或负数", "non-positive issued quantity",
                          "quantità prelevata pari a zero o negativa"),
}


def period_dates(period: dict) -> tuple[date | None, date | None]:
    """Same range the production report uses for the ask period."""
    if period.get("startDate") and period.get("endDate"):
        return date.fromisoformat(period["startDate"]), date.fromisoformat(period["endDate"])
    if period.get("periodType") == "all":
        return None, None
    year, start, end = period["year"], period["startMonth"], period["endMonth"]
    return date(year, start, 1), date(year, end, calendar.monthrange(year, end)[1])


@dataclass(frozen=True)
class Denied:
    """The caller may not see Blacklake cost data. kind: 'role' or 'scope'."""
    kind: str


def denied_text(denied, locale=DEFAULT_AI_LOCALE):
    """Say why, with no numbers. Wording follows the permission check, not the old 'no input data' line."""
    if denied.kind == "role":
        return localized_text(locale, "当前身份没有查看成本数据的权限，不能显示出成率。",
                              "Your role does not have permission to view cost data, so the production yield cannot be shown.",
                              "Il tuo ruolo non ha il permesso di vedere i dati dei costi, quindi la resa di produzione non può essere mostrata.")
    return localized_text(locale, "当前成本授权范围没有覆盖全部黑湖工单，不能显示出成率。",
                          "Your cost access does not cover all Blacklake work orders, so the production yield cannot be shown.",
                          "Il tuo accesso ai costi non copre tutti gli ordini di produzione di Blacklake, quindi la resa non può essere mostrata.")


async def read(http_request, factory_id, start, end, *, configured_source=False):
    """The cost page's payload; Denied when the caller may not see it; None when there is no Blacklake cost source."""
    from smartbi.api.factory_production_gold import COST_ROLE_DENIED, external_cost_permission_message

    data = await (external_production.load_external_cost(factory_id, start, end, configured_source=True)
                  if configured_source else external_production.load_external_cost(factory_id, start, end))
    if data is None:
        return None
    role = getattr(http_request.state, "role", None)
    message = await external_cost_permission_message(http_request, factory_id, role, data)
    if message:  # Same decision as the cost page.
        return Denied("role" if message == COST_ROLE_DENIED else "scope")
    return external_production.external_cost_payload(data)


def collected_at(payload):
    """Oldest of the two snapshots the yield is built from."""
    stamps = [payload.get(key) for key in ("costCollectedAt", "issueCollectedAt") if payload.get(key)]
    return min(stamps) if stamps else None


def _rate(value, locale):
    number = f"{Decimal(value).quantize(Decimal('0.1'), rounding=ROUND_HALF_UP)}"
    return (number.replace(".", ",") if locale == "it-IT" else number) + "%"


def _reasons(orders, locale):
    counts = Counter(row["yieldUnavailableReason"] for row in orders if row["yieldUnavailableReason"])
    tr = partial(localized_text, locale)
    sep = tr("、", ", ", ", ")
    return sep.join(
        tr(f"{_REASONS[key][0]} {count} 张", f"{_REASONS[key][1]}: {count}", f"{_REASONS[key][2]}: {count}")
        for key, count in sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    )


def answer(payload, period, product, locale=DEFAULT_AI_LOCALE, *, with_source=True):
    """Yield, comparable/total work orders, period, snapshot time and why orders were left out."""
    tr = partial(localized_text, locale)
    orders = payload["workOrders"]
    scope = payload["summary"]
    subject = ""
    if product:
        scope = next((row for row in payload["products"] if row["productCode"] == product), None)
        orders = [row for row in orders if row["productCode"] == product]
        name = next((row["productName"] for row in orders if row["productName"]), None)
        subject = f"{name}（{product}）" if name and name != product else product
    total = scope["workOrderCount"] if scope else 0
    comparable = scope["yieldComparableOrders"] if scope else 0
    stop = tr("。", ".", ".")
    source = ""
    stamp = collected_at(payload)
    if with_source and stamp:
        moment = external_production.collected_label(stamp, timezone_label=tr("北京时间", "Beijing time", "ora di Pechino"))
        source = tr(f"来源：黑湖 · 采集于 {moment}。", f"Source: Blacklake · collected at {moment}.",
                    f"Fonte: Blacklake · rilevazione del {moment}.")
    if not total:
        text = tr(f"{period}{subject}在黑湖快照里没有工单，无法计算出成率。",
                  f"{period}the Blacklake snapshot has no work orders{f' for {subject}' if subject else ''}, "
                  "so production yield cannot be calculated.",
                  f"{period}lo snapshot di Blacklake non contiene ordini di produzione"
                  f"{f' per {subject}' if subject else ''}, quindi non è possibile calcolare la resa.")
        return " ".join(part for part in (text, source) if part)
    reasons = _reasons(orders, locale)
    if not comparable:
        text = tr(f"{period}{subject}黑湖有 {total} 张工单，但没有一张能算出出成率，所以无法给出出成率。原因：{reasons}。",
                  f"{period}{subject + ': ' if subject else ''}Blacklake has {total} work orders but none can produce a "
                  f"yield, so production yield cannot be calculated. Reasons: {reasons}.",
                  f"{period}{subject + ': ' if subject else ''}Blacklake ha {total} ordini di produzione ma nessuno "
                  f"consente di calcolare la resa. Motivi: {reasons}.")
        return " ".join(part for part in (text, source) if part)
    rate = _rate(scope["yieldRate"], locale)
    text = tr(f"{period}{subject}出成率为 {rate}，按 {comparable} 张可比工单计算（共 {total} 张工单），"
              "即可比工单产出重量÷领料重量。",
              f"{period}{subject + ': ' if subject else ''}production yield was {rate}, from {comparable} comparable "
              f"work orders out of {total} (output weight divided by issued material weight).",
              f"{period}{subject + ': ' if subject else ''}la resa di produzione è {rate}, calcolata su {comparable} "
              f"ordini confrontabili su {total} (peso prodotto diviso peso del materiale prelevato).")
    parts = [text]
    if total > comparable:
        parts.append(tr(f"另有 {total - comparable} 张工单没有进入计算：{reasons}{stop}",
                        f"{total - comparable} work orders were left out: {reasons}{stop}",
                        f"{total - comparable} ordini sono stati esclusi dal calcolo: {reasons}{stop}"))
    if source:
        parts.append(source)
    return " ".join(parts)


def failure_text(locale):
    return localized_text(locale, "黑湖出成率数据读取失败，请重试。",
                          "Could not read the Blacklake yield data. Please try again.",
                          "Impossibile leggere i dati di resa di Blacklake. Riprova.")
