"""Verified native stock movement quantities, grouped by physical unit."""
import re
from dataclasses import dataclass

import pandas as pd

from .metrics import number
from .native_period import _stock_sentence, _unit_totals, has_token


@dataclass(frozen=True)
class Movement:
    source: str
    date: str
    quantity: str
    unit: str


# Each direction uses one verified event source. Joint datasets and cumulative
# balances cannot supply event counts.
_MOVEMENTS = {
    "receipts": Movement("purchase", "日期", "入库数量", "单位"),
    "shipments": Movement("finished-goods-shipment", "发货日期", "数量", "数量单位"),
    "issues": Movement("wip-flow", "日期", "流量", "单位"),
}
_OBJECT = re.compile(
    r"库存|物料|原料|成品|货物|\b(?:stock|inventory|goods|giacenz[ae]|scort[ae]|inventario|magazzino|merc[ei])\b"
)
_DIRECTIONS = {
    "receipts": re.compile(
        r"收货|入库|收到|进货|(?:收|入|进)(?=了|过|多少)"
        r"|\b(?:receiv(?:e[ds]?|ing)|receipts?|inbound|came in|ricev\w+|ricezion\w+|entrat[ae])\b"
    ),
    "shipments": re.compile(
        r"出库|出货|发货|发出|(?:出|发)(?=了|过|多少)"
        r"|\b(?:ship(?:s|ped|ping|ments?)?|dispatch(?:es|ed|ing)?|deliver(?:s|ed|ing|ies|y)?|outbound"
        r"|spedi\w+|scaric\w+|uscit[ae])\b"
    ),
    "issues": re.compile(r"领用|领料|\b(?:issu(?:e[ds]?|ing)|prelev\w+|preliev\w+)\b"),
    "unavailable": re.compile(
        r"退料|调拨|盘点|\b(?:return(?:s|ed|ing)?|transfer(?:s|red|ring)?|stocktak(?:e|ing)"
        r"|stock count(?:ed)?|counted|res[ei]|trasfer\w+|moviment\w+|inventariazion\w+|contat[oaie])\b"
    ),
}
# These Chinese action compounds already name the object or stock operation.
_IMPLICIT_OBJECT = re.compile(r"收货|入库|出库|出货|发货|进货|领用|领料|退料|调拨|盘点")
_OTHER_METRIC = re.compile(
    r"金额|多少钱|价格|单价|售价|总价|成本|货值|收入|营收|利润|销售额|采购额"
    r"|支付|支出|付款|货款|回款|花费|花了|付了|产量|产出量|良品|不良|报工|工序"
    r"|比率|占比|对比|趋势|余额|剩余|还剩|结余"
    r"|\b(?:costs?|prices?|values?|revenues?|money|paid|pay(?:ments?)?|spend|spent|turnover"
    r"|production|output|rate|trend|compare|usd|eur|rmb"
    r"|available|remaining|on hand|(?:stock|inventory) left|(?:sales|purchase) amount"
    r"|cost(?:[aio]|ano|are)|prezz[oi]|valor[ei]|import[oi]|fatturato|spes[aeo]|pag(?:at[oaie]|amento|are)"
    r"|produzion[ei]|tasso|andamento|confront\w*"
    r"|disponibil[ei]|rimast[oaie]|restan[oa]|residu[oaie])\b"
)
_DATED = re.compile(
    r"今天|今日|昨天|昨日|前天|明天|每天|每日|逐日|上周|本周|这周"
    r"|(?:周|星期)[一二三四五六日天末]|近来|近期|上月|本月|当月|这个月"
    r"|去年|今年|前年|本季度|上个季度|(?<!\d)\d{1,4}\s*(?:年|月|日|号)"
    r"|\b\d{1,4}[-–—/.]\d{1,2}(?:[-/.]\d{1,4})?\b|\b(?:19|20)\d{2}\b"
    r"|\b(?:today(?:'s)?|yesterday|tomorrow|oggi|ieri|domani|stamattina|stasera|this (?:morning|afternoon|evening)|"
    r"(?:(?:last|past|this|next|ultim[ioae]|scors[oa]|quest[oa])\s+(?:\d+\s+)?"
    r"(?:days?|weeks?|months?|quarters?|years?|giorn[io]|settiman[ae]|mes[ei]|ann[io]))|"
    r"(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday"
    r"|lunedì|martedì|mercoledì|giovedì|venerdì|sabato|domenica)"
    r"|(?:january|february|march|april|june|july|august|september|october|november|december"
    r"|gennaio|febbraio|marzo|aprile|maggio|giugno|luglio|agosto|settembre|ottobre|novembre|dicembre))\b"
    r"|\b(?:in|since|during|last|this)\s+may\b|\bmay\s+\d{1,2}\b"
)


def recognize(question: str) -> str | None:
    sentence = _stock_sentence(question)
    if (not (_OBJECT.search(sentence) or _IMPLICIT_OBJECT.search(sentence))
            or _OTHER_METRIC.search(sentence) or has_token(sentence) or _DATED.search(sentence)):
        return None
    kinds = [kind for kind, verbs in _DIRECTIONS.items() if verbs.search(sentence)]
    if len(kinds) > 1:
        return "unavailable"
    if kinds == ["issues"] and re.search(r"物料|原料|\b(?:raw materials?|materie prime)\b", sentence):
        return "unavailable"
    return kinds[0] if kinds else None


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
