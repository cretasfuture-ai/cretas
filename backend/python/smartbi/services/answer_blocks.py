"""Wire blocks for deterministic upload answers. All labels are plain text."""

import re
from decimal import Decimal
from fractions import Fraction

from common.llm_egress_text import redact_texts
from common.llm_redactor import PlaceholderAllocator, redact_text
from common.smartbi_analysis_cache import cached_response, result_key
from smartbi.services.insight_price_visibility import contains_amount_label, is_price_label

SCHEMA = 1
_UUID = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I)
_SECRET = re.compile(
    r"保密|机密|配方|工艺参数|密码|密钥|身份证|银行卡|token|password|secret|recipe|formula|"
    r"confiden\w*|ricetta|segreto|codice fiscale", re.I,
)
_COPY = {
    "zh-CN": {
        "how": "系统按数据计算，看怎么算的", "dates": "看全部日期", "days": "有记录天数",
        "share": "占比", "max": "最高", "min": "最低", "top": "{label}最高，为{value}。",
        "more": "{dates} 等 {count} 天",
        "rows": "纳入计算：{count} 行", "partial": "部分周期的记录未覆盖整期，比较时请留意有记录天数。",
        "detail": "仅明细行", "dated": "仅有日期和有效指标的明细行",
        "total": "明细行求和。", "group": "按组对明细求和。",
        "group_share": "按组对明细求和，再除以全部明细合计得到占比。",
        "group_mean": "先对组内同一天求和，再除以该组有记录的天数。",
        "daily": "先汇总每天的记录，再按所问指标求日均或极值。",
        "ratio": "分别汇总分子和分母后计算比率。",
        "hidden": "该结果包含需要隐藏的数据，无法显示。",
        "missing": "当前数据源没有「{field}」，无法回答。",
        "missing_generic": "当前数据源缺少回答这个问题所需的字段。",
        "available": "可用字段", "total_question": "「{field}」合计是多少？",
        "daily_question": "「{field}」的日均是多少？",
        "total_label": "看合计", "daily_label": "看日均",
    },
    "en-US": {
        "how": "Calculated from the data. See how", "dates": "See all dates", "days": "Recorded days",
        "share": "Share", "max": "Highest", "min": "Lowest", "top": "{label} is highest at {value}.",
        "more": "{dates} and others ({count} days)",
        "rows": "Rows included: {count}", "partial": "Some periods are incomplete. Compare them using the recorded day counts.",
        "detail": "Detail rows only", "dated": "Detail rows with a date and a usable measurement",
        "total": "Sum the detail rows.", "group": "Sum the detail rows within each group.",
        "group_share": "Sum the detail rows within each group, then divide by the overall total for each share.",
        "group_mean": "Sum the rows for each day within a group, then divide by that group's recorded days.",
        "daily": "Sum each day's records, then calculate the requested average or extreme.",
        "ratio": "Sum the numerator and denominator separately before dividing.",
        "hidden": "This result contains data that must be hidden.",
        "missing": "The data source does not contain {field}, so the question cannot be answered.",
        "missing_generic": "The data source does not contain the fields needed to answer this question.",
        "available": "Available fields", "total_question": "What is the total for «{field}»?",
        "daily_question": "What is the daily average for «{field}»?",
        "total_label": "See the total", "daily_label": "See the daily average",
    },
    "it-IT": {
        "how": "Calcolato dai dati. Vedi il calcolo", "dates": "Vedi tutte le date", "days": "Giorni registrati",
        "share": "Quota", "max": "Massimo", "min": "Minimo", "top": "{label} ha il valore più alto: {value}.",
        "more": "{dates} e altre date ({count} giorni)",
        "rows": "Righe incluse: {count}", "partial": "Alcuni periodi sono incompleti. Per il confronto considera i giorni registrati.",
        "detail": "Solo righe di dettaglio", "dated": "Righe di dettaglio con una data e una misura valida",
        "total": "Somma delle righe di dettaglio.", "group": "Somma delle righe di dettaglio per gruppo.",
        "group_share": "Somma per gruppo divisa per il totale di tutte le righe di dettaglio.",
        "group_mean": "Somma prima le righe per giorno all'interno del gruppo, poi dividi per i giorni registrati nel gruppo.",
        "daily": "Somma i dati di ogni giorno, poi calcola la media o l'estremo richiesto.",
        "ratio": "Somma separatamente numeratore e denominatore prima di calcolare il rapporto.",
        "hidden": "Il risultato contiene dati che devono essere oscurati.",
        "missing": "La fonte non contiene {field}, quindi non è possibile rispondere.",
        "missing_generic": "La fonte non contiene i campi necessari per rispondere.",
        "available": "Campi disponibili", "total_question": "Qual è il totale di «{field}»?",
        "daily_question": "Qual è la media giornaliera di «{field}»?",
        "total_label": "Vedi il totale", "daily_label": "Vedi la media giornaliera",
    },
}
_STEAM = {"zh-CN": "蒸汽压力", "en-US": "steam pressure", "it-IT": "pressione del vapore"}


def publishable_label(value: str) -> bool:
    """Guard data-provided labels before sharing them across text and blocks."""
    if not value.isprintable() or _UUID.search(value) or _SECRET.search(value) or contains_amount_label(value):
        return False
    if redact_text(value, allocator=PlaceholderAllocator()).did_redact:
        return False
    checked = redact_texts([value], detect_names=False)
    return not checked.refusal and checked.texts == [value]


def withheld(locale):
    return _COPY[locale]["hidden"]


def conclusion(text, *emphasized):
    return {"text": text, "emphasis": list(emphasized)}


class AnswerBlocks:
    """Project display values that were already computed for the text answer."""

    def __init__(self, locale, formatter, unit):
        self.words = _COPY[locale]
        self.format = formatter
        self.unit = unit

    def metric(self, label, value, context=None):
        return {"label": label, "display": self.format(value), **({"context": context} if context else {})}

    def date_context(self, dates):
        preview = ", ".join(dates[:3])
        return self.words["more"].format(dates=preview, count=len(dates)) if len(dates) > 3 else preview

    @staticmethod
    def column(label, kind="text", unit=""):
        return {"label": label, "kind": kind, **({"unit": unit} if unit else {})}

    def number(self, value, *, percent=False):
        if isinstance(value, Fraction):
            value = Decimal(value.numerator) / Decimal(value.denominator)
        return {"value": float(value * 100 if percent else value),
                "display": self.format(value * 100 if percent else value, "")}

    def grouped(self, label, group, values, *, time_series, shares=None, counts=None):
        leader = max(values, key=values.get)
        value = self.format(values[leader])
        heading = conclusion(self.words["top"].format(label=leader, value=value), value)
        if len(values) == 1:
            item = {"type": "metrics", "items": [self.metric(leader, values[leader])]}
            if counts:
                item["items"][0]["context"] = f"{self.words['days']}: {counts[leader]}"
            return heading, item
        columns = [self.column(group), self.column(label, "number", self.unit)]
        if shares:
            columns.append(self.column(self.words["share"], "percent", "%"))
        if counts:
            columns.append(self.column(self.words["days"], "number"))
        row_count = len(values)
        rows = []
        for key in list(values)[:10 if row_count > 20 else row_count]:
            row = [key, self.number(values[key], percent=self.unit == "%")]
            if shares:
                row.append(self.number(shares[key], percent=True))
            if counts:
                row.append({"value": int(counts[key]), "display": str(counts[key])})
            rows.append(row)
        return heading, {
            "type": "table", "columns": columns, "rows": rows, "rowCount": row_count,
            "initialView": "chart" if time_series and row_count >= 3 else "table",
            "tableCollapsed": time_series and row_count > 31,
        }

    def calculation(self, field_names, formula, row_count, date_range, *, dated=False, calendar_filter=""):
        return {
            "type": "details", "kind": "calculation", "title": self.words["how"],
            "fields": list(dict.fromkeys(field_names)), "formula": self.words[formula],
            "filter": self.words["dated" if dated else "detail"] + (f" ({calendar_filter})" if calendar_filter else ""),
            "scope": self.words["rows"].format(count=row_count),
            **({"dateRange": list(date_range)} if date_range else {}),
        }

    @staticmethod
    def payload(heading, items):
        return {"schema": SCHEMA, "conclusion": heading, "items": items}


def missing_field_blocks(missing, question, fields, locale, *, metric=None, has_date=False):
    """Display the planner's refusal without reusing its unverified prose."""
    words = _COPY[locale]
    if missing in _STEAM.values():
        missing = _STEAM[locale]
    named_parts = [part for part in missing.split("/") if part and part.casefold() in question.casefold()]
    text = words["missing_generic"]
    if named_parts and all(publishable_label(name) for name in named_parts):
        text = words["missing"].format(field=" / ".join(named_parts))
    names = [name for name in fields if publishable_label(name) and not is_price_label(name)]
    items = [{"type": "details", "kind": "fields", "title": words["available"], "fields": names}]
    if metric in names:
        items[0]["followUps"] = [
            {"label": words[f"{kind}_label"], "question": words[f"{kind}_question"].format(field=metric)}
            for kind in (("total", "daily") if has_date else ("total",))
        ]
    return AnswerBlocks.payload(conclusion(text), items)


async def cached_upload_answer(scope, question, upload_id, data_version, field_meta, generate):
    """Version only the deterministic response cache, leaving text caches readable."""
    key = result_key(scope, "chat-upload-direct", (upload_id, data_version, field_meta),
                     prompt_version=f"blocks-{SCHEMA}", model_version="deterministic-v1", question=question)

    async def compute():
        outcome = generate()
        return {"outcome": (
            dict(kind=outcome.kind, text=outcome.text, answer=outcome.answer,
                 charts=outcome.charts, blocks=outcome.blocks) if outcome is not None else None
        )}

    result = await cached_response(key, compute, cacheable=lambda value: bool(
        value["outcome"] and value["outcome"]["blocks"]
    ))
    return result.pop("outcome"), result
