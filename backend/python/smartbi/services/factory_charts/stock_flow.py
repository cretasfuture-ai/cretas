"""Verified native stock movement quantities, grouped by physical unit."""
import re
from dataclasses import dataclass

import pandas as pd

from .metrics import number
from .native_period import _stock_sentence, _unit_totals


@dataclass(frozen=True)
class Movement:
    source: str
    date: str
    quantity: str
    unit: str
    forms: str


# Complete, supported question forms. Each intent uses one independently
# verified source; joint datasets and cumulative balances never supply counts.
_MOVEMENTS = {
    "receipts": Movement(
        "purchase", "日期", "入库数量", "单位",
        r"(?:采购|物料|库存)?(?:收货|入库)(?:了)?(?:多少(?:库存|物料)?|量)|收到(?:了)?多少(?:库存|物料)"
        r"|how much (?:stock|inventory) (?:was|has been) received|how much (?:stock|inventory) came in|(?:goods|stock) receipts"
        r"|quant[eo] (?:giacenze sono state ricevute|scorte sono state ricevute|inventario è stato ricevuto)"
        r"|entrate di (?:magazzino|giacenze|scorte)",
    ),
    "shipments": Movement(
        "finished-goods-shipment", "发货日期", "数量", "数量单位",
        r"(?:成品|库存)?(?:发货|出库)(?:了)?(?:多少(?:库存|成品)?|量)|发出(?:了)?多少(?:库存|成品)"
        r"|how much (?:stock|inventory) (?:was|has been) (?:shipped|dispatched|delivered)|(?:goods|stock) shipments"
        r"|quant[eo] (?:giacenze sono state spedite|scorte sono state spedite|inventario è stato scaricato)"
        r"|uscite di (?:magazzino|giacenze|scorte)",
    ),
    "issues": Movement(
        "wip-flow", "日期", "流量", "单位",
        r"(?:半成品|库存)?(?:领用|领料)(?:了)?(?:多少(?:库存|半成品)?|量)"
        r"|how much (?:stock|inventory) was issued|goods issue(?: quantity)?"
        r"|quant[eo] (?:giacenze sono state prelevate|scorte sono state prelevate|inventario è stato prelevato)"
        r"|prelievi di (?:magazzino|giacenze|scorte)",
    ),
}
_WITHOUT_SOURCE = re.compile(
    r"(?:库存|物料)?(?:退料|调拨|盘点)(?:了)?(?:多少(?:库存|物料)?|量)"
    r"|物料(?:领用|领料)(?:了)?(?:多少(?:物料)?|量)|(?:领用|领料)(?:了)?多少物料"
    r"|how much (?:stock|inventory) (?:was|has been) (?:returned|transferred|counted)"
    r"|(?:stock|inventory) (?:returns|transfers|stocktake)"
    r"|quant[eo] (?:giacenze sono state|scorte sono state) (?:rese|trasferite|movimentate|contate)"
    r"|(?:resi|trasferimenti|inventariazione) di (?:magazzino|giacenze|scorte)"
)


def recognize(question):
    sentence = _stock_sentence(question)
    if _WITHOUT_SOURCE.fullmatch(sentence):
        return "unavailable"
    return next((key for key, movement in _MOVEMENTS.items()
                 if re.fullmatch(movement.forms, sentence)), None)


def verified_reading(kind, datasets, start=None, end=None):
    movement = _MOVEMENTS.get(kind)
    if movement is None:
        return None
    frames = [dataset.frame for dataset in datasets
              if dataset.source.split(" · ", 1)[0] == movement.source and not dataset.frame.empty]
    # Each adapter emits one native dataset. Duplicate datasets cannot be
    # added together without proving that their event rows are disjoint.
    if len(frames) != 1 or not {movement.date, movement.quantity, movement.unit}.issubset(frames[0].columns):
        return None
    frame = frames[0]
    timestamps = pd.to_datetime(frame[movement.date], errors="coerce")
    valid = timestamps.notna() & frame[movement.quantity].map(number).gt(0) & frame[movement.unit].map(
        lambda value: isinstance(value, str) and bool(value.strip()))
    if start and end:
        valid &= timestamps.dt.normalize().between(pd.Timestamp(start), pd.Timestamp(end))
    if not valid.any():
        return None
    days = timestamps[valid].dt.date
    return {
        "kind": kind,
        "start": days.min().isoformat(),
        "end": days.max().isoformat(),
        "totals": _unit_totals(frame.loc[valid], movement.quantity, movement.unit),
    }
