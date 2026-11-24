"""Facts inferred from a version of one full upload, never from a question."""
import hashlib
import json
import re
from dataclasses import asdict, dataclass
from decimal import Decimal, InvalidOperation

import pandas as pd

from smartbi.services.materialized_analytics.compute.polars_backend import _META_LABELS
from smartbi.services.question_chart import is_rate_column
from smartbi.services.row_level_qa import _date_column, _has_date_role, hash_escaped_column, is_code_column

from .normalization import canonical

# Entity: additive measure header.
ADDITIVE = re.compile(r"产量|数量|销量|出货量|入库量|出库量|件数|良品数|废品数|趟次|批数|重量|金额|营业额|收入|支出|用量|工时|\b(?:production|output|quantity|units|weight|count|volume|revenue|sales amount|consumption|produzione|quantità|pezzi|peso|ricavi|consumo)\b", re.I)
# Entity: non-additive measure header.
INTENSIVE = re.compile(r"单价|均价|平均|单位成本|单耗|温度|湿度|压力|库存|人数|价格|评分|指数|累计|余额|期末|\b(?:price|average|mean|temperature|humidity|pressure|stock|inventory|headcount|balance|prezzo|temperatura|umidità)\b", re.I)
# Entity: physical or monetary unit in a measure header.
UNIT = re.compile(r"(?:[(（]\s*(kg|g|t|pcs|min|minutes?|°C|℃|%|kg/h|USD|CNY|元|公斤|分钟|件|箱)\s*[)）]|(?<![a-z])(kg|°C|℃|%))$", re.I)
# Entity: grouped numeric cell literal.
GROUPED = re.compile(r"[+-]?\d{1,3}(?:,\d{3})+(?:\.\d+)?")
SUMMARY = {canonical(s) for s in _META_LABELS} | {"subtotal", "grand total", "totale", "subtotale", "小计"}
GROUP_HEADERS = {"产品", "产品名称", "机台", "车间", "product", "product name", "machine", "workshop",
                 "prodotto", "nome prodotto", "macchina", "reparto"}


def numeric(value):
    raw = str(value).strip()
    if GROUPED.fullmatch(raw):
        raw = raw.replace(",", "")
    try:
        number = Decimal(raw)
    except InvalidOperation:
        return None
    return number if number.is_finite() else None


def present(series):
    return series.notna() & series.astype("string").str.strip().ne("").fillna(False)


def physical_unit(value):
    return not value or bool(UNIT.fullmatch(f"({value})") or UNIT.fullmatch(value))


def detail_rows(frame, keys, additive=()):
    if not keys:
        return frame
    labels = frame[list(keys)].apply(lambda s: s.astype("string").str.strip().map(
        lambda v: canonical(v) if pd.notna(v) else ""))
    detail = frame.loc[~labels.isin(SUMMARY).any(axis=1)]
    if not additive:
        return detail
    # A computed subtotal has a populated group prefix and a blank lower
    # grouping level. Fully keyed equal rows remain independent detail rows.
    keys_present = labels.loc[detail.index].ne("")
    complete = detail.loc[keys_present.all(axis=1)]
    candidates = detail.loc[~keys_present.all(axis=1)]
    excluded = []
    for index, row in candidates.iterrows():
        prefix = [key for key in keys if keys_present.at[index, key]]
        if not prefix or prefix != list(keys[:len(prefix)]):
            continue
        peers = complete.loc[labels.loc[complete.index, prefix].eq(labels.loc[index, prefix]).all(axis=1)]
        if len(peers) < 2:
            continue
        expected = [numeric(row[col]) for col in additive]
        operands = [peers[col].map(numeric).tolist() for col in additive]
        if all(total is not None and None not in vals and total == sum(vals)
               for total, vals in zip(expected, operands)):
            excluded.append(index)
    # A fully keyed subtotal must uniquely equal the vector sum of at least
    # two other rows in its group. Repeated detail vectors are left intact.
    for _, group in complete.groupby([labels.loc[complete.index, key] for key in keys], sort=False):
        if len(group) < 3:
            continue
        vectors = [tuple(numeric(value) for value in row)
                   for row in group[list(additive)].itertuples(index=False, name=None)]
        if any(None in vector for vector in vectors):
            continue
        totals = tuple(map(sum, zip(*vectors)))
        candidates = [index for index, vector in zip(group.index, vectors)
                      if any(vector) and all(value * 2 == total for value, total in zip(vector, totals))]
        if len(candidates) == 1:
            excluded.extend(candidates)
    return detail.drop(index=excluded)


def dates(series):
    _, parsed = _date_column(series.to_frame(), [{"original_name": series.name, "is_time": True}], allow_missing=True)
    if parsed is None:
        return pd.Series(None, index=series.index, dtype=object)
    return parsed.dt.date.where(parsed.notna(), None)


@dataclass(frozen=True)
class Column:
    name: str
    role: str
    unit: str = ""
    additive: bool = False
    values: tuple[str, ...] = ()
    num: tuple[str, ...] = ()
    den: tuple[str, ...] = ()
    date_range: tuple[str, ...] = ()
    escaped_codes: bool = False
    mixed_units: bool = False
    group_key: bool = False

    def literal(self, value):
        raw = str(value).strip()
        return raw.removeprefix("#") if self.escaped_codes else raw

    def compare(self, value):
        text = self.literal(value)
        return canonical(text) if self.escaped_codes else text


@dataclass(frozen=True)
class SchemaCard:
    version: str
    columns: tuple[Column, ...]
    grain: str
    fingerprint: str

    @property
    def fields(self):
        return {c.name: c for c in self.columns}


def _operands(expression, names):
    text = expression.strip()
    if text in names:
        return (text,)
    text = text.removeprefix("(").removesuffix(")")
    parts = tuple(p.strip() for p in text.split("+"))
    resolved = []
    for part in parts:
        candidates = [part] if part in names else [n for n in names if part and n.startswith(part)]
        if len(candidates) != 1:
            return ()
        resolved.append(candidates[0])
    return tuple(resolved)


def _formula(name, names):
    for i, char in enumerate(name):
        if char not in "(（" or name[-1] not in ")）":
            continue
        body = name[i+1:-1].replace("（", "(").replace("）", ")")
        for j, sep in enumerate(body):
            if sep == "/":
                num, den = _operands(body[:j], names), _operands(body[j+1:], names)
                if num and den:
                    return num, den
    return (), ()


def build_card(frame, field_meta=(), *, version, grain="row"):
    if not frame.columns.is_unique or not all(isinstance(n, str) and n for n in frame):
        raise ValueError("columns must have distinct nonempty names")
    meta = {f["original_name"]: f for f in field_meta or ()}
    source = frame
    unit_fields = [n for n in source if n.casefold() in {"单位", "计量单位", "unit", "uom", "unità"}]
    columns = []
    for name, series in source.items():
        f = meta.get(name, {})
        if _has_date_role(series, f):
            valid = dates(series).dropna()
            bounds = (valid.min().isoformat(), valid.max().isoformat()) if len(valid) else ()
            columns.append(Column(name, "time", date_range=bounds, group_key=True))
            continue
        num, den = _formula(name, source.columns)
        rate = bool(num or f.get("is_ratio", is_rate_column(name) and not INTENSIVE.search(name)))
        measure = (f.get("is_measure") or pd.api.types.is_numeric_dtype(series)
                   or ADDITIVE.search(name) or INTENSIVE.search(name) or rate)
        if is_code_column(name) or (f.get("is_dimension") and not f.get("is_measure")) or not measure:
            escaped = hash_escaped_column(series, f)
            values = {str(v).strip() for v in series.dropna() if str(v).strip()}
            if escaped:
                values = {v.removeprefix("#") for v in values}
            group_key = bool(f.get("is_group_key") or is_code_column(name) or canonical(name) in GROUP_HEADERS)
            columns.append(Column(name, "dimension", values=tuple(sorted(values)), escaped_codes=escaped,
                                  group_key=group_key))
            continue
        match = UNIT.search(name)
        unit = f.get("unit") or ("%" if rate else "") or (match and (match[1] or match[2])) or ""
        if not unit and name.endswith("分钟"):
            unit = "min"
        additive = bool(f.get("additive", ADDITIVE.search(name) or name.endswith("分钟"))) and not (rate or INTENSIVE.search(name))
        mixed = False
        if unit_fields and f.get("uses_row_unit", canonical(name) in {"产量", "数量", "production", "quantity", "produzione"}):
            units = {str(v).strip() for col in unit_fields for v in source[col].dropna() if str(v).strip()}
            aliases = {"千克": "kg", "公斤": "kg"}
            units = {aliases.get(v, v) for v in units}
            mixed = len(units | ({aliases.get(unit, unit)} if unit else set())) > 1
            if len(units) == 1 and not unit:
                unit = next(iter(units))
        columns.append(Column(name, "rate" if rate else "measure", unit, additive, num=num, den=den, mixed_units=mixed))
    data = json.dumps([grain, [asdict(c) for c in columns]], ensure_ascii=False, sort_keys=True)
    return SchemaCard(str(version), tuple(columns), grain, hashlib.sha256(data.encode()).hexdigest())


class SchemaCache:
    """One entry per owner instance. Scope includes tenant, upload and metadata revision."""
    def __init__(self):
        self._entry = None

    def get(self, tenant, upload, version, frame, field_meta=(), *, grain="row"):
        key = (tenant, upload, version, grain)
        entry = self._entry
        if entry is None or entry[0] != key:
            entry = key, build_card(frame, field_meta, version=version, grain=grain)
            self._entry = entry
        return entry[1]
