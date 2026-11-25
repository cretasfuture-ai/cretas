"""Answer Blacklake yield questions from the same result the production-cost page shows.

The number comes straight from ``load_external_cost`` + ``external_cost_payload`` (the
``/external-cost`` endpoint's pair) and the same permission check. No second formula here.
"""
from collections import Counter
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from functools import partial

from common.ai_output_language import DEFAULT_AI_LOCALE
from smartbi.services import external_production

from . import conversation, engine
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


@dataclass(frozen=True)
class Denied:
    """The caller may not see Blacklake cost data. kind: 'role', 'scope' or 'unavailable' (check failed)."""
    kind: str


def denied_text(denied, locale=DEFAULT_AI_LOCALE):
    """Say why, with no numbers. Wording follows the permission check."""
    tr = partial(localized_text, locale)
    if denied.kind == "role":
        return tr("当前身份没有查看成本数据的权限，不能显示出成率。",
                  "Your role does not have permission to view cost data, so the production yield cannot be shown.",
                  "Il tuo ruolo non ha il permesso di vedere i dati dei costi, quindi la resa di produzione non può essere mostrata.")
    if denied.kind == "unavailable":
        return tr("暂时无法核对成本权限，请稍后重试，所以不能显示出成率。",
                  "Cost permissions cannot be verified right now. Please try again later; the production yield is not shown.",
                  "Al momento non è possibile verificare i permessi sui costi. Riprova più tardi; la resa di produzione non viene mostrata.")
    return tr("当前成本授权范围没有覆盖全部黑湖工单，不能显示出成率。",
              "Your cost access does not cover all Blacklake work orders, so the production yield cannot be shown.",
              "Il tuo accesso ai costi non copre tutti gli ordini di produzione di Blacklake, quindi la resa non può essere mostrata.")


def by_stage_text(locale=DEFAULT_AI_LOCALE):
    return localized_text(
        locale,
        "黑湖只有整张工单的出成率，没有按工序拆分的投入量，所以不能给出各工序的出成率。整体出成率可以直接问「出成率」。",
        "Blacklake only has a yield for whole work orders and no input quantities by stage, so a per-stage yield "
        "cannot be given. Ask for the production yield to get the overall figure.",
        "Blacklake ha la resa solo per ordini di produzione interi e nessuna quantità in ingresso per fase, quindi non "
        "è possibile indicare la resa per fase. Chiedi la resa di produzione per il dato complessivo.")


async def read(http_request, factory_id, start, end, *, configured_source=False):
    """The cost page's payload; Denied when the caller may not see it; None when there is no Blacklake cost source."""
    from smartbi.api.factory_production_gold import external_cost_denial

    data = await (external_production.load_external_cost(factory_id, start, end, configured_source=True)
                  if configured_source else external_production.load_external_cost(factory_id, start, end))
    if data is None:
        return None
    role = getattr(http_request.state, "role", None)
    kind, message = await external_cost_denial(http_request, factory_id, role, data)
    if message:  # Same decision as the cost page.
        return Denied(kind)
    return external_production.external_cost_payload(data)


def collected_at(payload):
    """Oldest of the two snapshots the yield is built from."""
    stamps = [payload.get(key) for key in ("costCollectedAt", "issueCollectedAt") if payload.get(key)]
    return min(stamps) if stamps else None


def cost_subjects(payload):
    """Products that have work orders in the cost snapshot, with the same ids the ask flow uses."""
    subjects = []
    for row in payload["products"]:
        code, name = row["productCode"], row["productName"] or row["productCode"]
        if code:
            subjects.append({"id": engine._subject_id("id", f"blacklake:{code}"), "sku": code, "name": name,
                             "label": f"{name} · {code}" if name != code else code})
    return subjects


def pick_product(payload, question, *, chosen=None, carried=None, code=None):
    """Which product the question is about: ('one', subject), ('all', None), ('none', None) or ('ambiguous', None).

    Exact matches against the cost snapshot only. A product that was asked for but is not in the snapshot is
    'none'; it never falls back to the factory-wide figure.
    """
    subjects = cost_subjects(payload)
    by_id = {item["id"]: item for item in subjects}
    if chosen:
        return ("one", by_id[chosen]) if chosen in by_id else ("none", None)
    if code:
        match = next((item for item in subjects if item["sku"] == code), None)
        return ("one", match) if match else ("none", None)
    subject_id, error = conversation.resolve_subject(question, subjects)
    if subject_id:
        return "one", by_id[subject_id]
    # Exact product name written in the question (no sentence rules, a plain containment check).
    named = [item for item in subjects if len(item["name"]) >= 2 and item["name"] != item["sku"]
             and item["name"] in question]
    if len(named) == 1:
        return "one", named[0]
    if named:
        return "ambiguous", None
    if error:
        return ("ambiguous" if "多个" in error else "none"), None
    if carried:
        return ("one", by_id[carried]) if carried in by_id else ("none", None)
    return "all", None


def _rate(value, locale):
    number = f"{Decimal(value).quantize(Decimal('0.1'), rounding=ROUND_HALF_UP)}"
    return (number.replace(".", ",") if locale == "it-IT" else number) + "%"


def _reasons(orders, locale):
    counts = Counter(row["yieldUnavailableReason"] for row in orders if row["yieldUnavailableReason"])
    tr = partial(localized_text, locale)
    return tr("、", ", ", ", ").join(
        tr(f"{_REASONS[key][0]} {count} 张", f"{_REASONS[key][1]}: {count}", f"{_REASONS[key][2]}: {count}")
        for key, count in sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    )


def answer(payload, period, kind, product, locale=DEFAULT_AI_LOCALE):
    """(text, answered): yield, comparable/total work orders, period and why orders were left out."""
    tr = partial(localized_text, locale)
    if kind == "none":
        return tr(f"{period}这个产品在本期黑湖工单里没有成本记录，不能给出成率。",
                  f"{period}this product has no cost records in this period's Blacklake work orders, so no yield can be given.",
                  f"{period}questo prodotto non ha registrazioni di costo negli ordini di produzione Blacklake di questo "
                  "periodo, quindi non è possibile indicare la resa."), False
    if kind == "ambiguous":
        return tr(f"{period}问题里的产品名对应多个产品，请写明产品编码。",
                  f"{period}the product name matches several products. Please give the product code.",
                  f"{period}il nome del prodotto corrisponde a più prodotti. Indica il codice prodotto."), False
    orders, scope = payload["workOrders"], payload["summary"]
    label = None
    if kind == "one":
        sku = product["sku"]
        scope = next((row for row in payload["products"] if row["productCode"] == sku), None)
        orders = [row for row in orders if row["productCode"] == sku]
        label = tr(f"{product['name']}（{sku}）", f"{product['name']} ({sku})", f"{product['name']} ({sku})")
        if product["name"] == sku:
            label = sku
    who_zh = label or "全厂"
    who = label or tr("全厂", "factory-wide", "dell'intera fabbrica")
    lead = who + tr("", ": ", ": ") if label else ""
    total = scope["workOrderCount"] if scope else 0
    comparable = scope["yieldComparableOrders"] if scope else 0
    stop = tr("。", ".", ".")
    if not total:
        return tr(f"{period}{who_zh}在黑湖快照里没有工单，不能给出出成率。",
                  f"{period}{lead}the Blacklake snapshot has no work orders"
                  f"{'' if label else ' for the whole factory'}, so production yield cannot be given.",
                  f"{period}{lead}lo snapshot di Blacklake non contiene ordini di produzione"
                  f"{'' if label else ' per l’intera fabbrica'}, quindi non è possibile indicare la resa."), False
    reasons = _reasons(orders, locale)
    if not comparable:
        return tr(f"{period}{who_zh}有 {total} 张工单，但没有一张能算出出成率，所以不能给出出成率。原因：{reasons}。",
                  f"{period}{lead}Blacklake has {total} work order{'s' if total != 1 else ''} but none can produce "
                  f"a yield, so production yield cannot be given. Reasons: {reasons}.",
                  f"{period}{lead}Blacklake ha {total} ordin{'e' if total == 1 else 'i'} di produzione ma nessuno "
                  f"consente di calcolare la resa. Motivi: {reasons}."), False
    rate = _rate(scope["yieldRate"], locale)
    en_orders = lambda n: f"{n} work order{'s' if n != 1 else ''}"
    text = tr(f"{period}{who_zh}出成率为 {rate}，按 {comparable} 张可比工单计算（共 {total} 张工单）。"
              "算法：可比工单的产出重量÷领料重量。",
              f"{period}{who + ' ' if not label else lead}production yield was {rate}, from {comparable} comparable "
              f"{en_orders(comparable)[len(str(comparable)) + 1:]} out of {total} (output weight divided by issued "
              "material weight).",
              f"{period}{lead}la resa di produzione{'' if label else ' ' + who} è {rate}, calcolata su {comparable} "
              f"ordin{'e confrontabile' if comparable == 1 else 'i confrontabili'} (ordini totali: {total}; peso prodotto diviso "
              "peso del materiale prelevato).")
    left = total - comparable
    if not left:
        return text, True
    return text + tr("", " ", " ") + tr(
        f"另有 {left} 张工单没有进入计算：{reasons}{stop}",
        f"{en_orders(left)} {'was' if left == 1 else 'were'} left out: {reasons}{stop}",
        f"{left} ordin{'e è stato escluso' if left == 1 else 'i sono stati esclusi'} dal calcolo: {reasons}{stop}"), True
