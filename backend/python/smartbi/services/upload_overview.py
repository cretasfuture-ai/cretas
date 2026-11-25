"""Server-side overview of a bound upload.

Used when the planner positively decided that the question needs no specific
calculation (a general description of the table). Everything below is computed
from the frame of this turn; no model prose is involved. The frame handed in is
already the approved one: restricted callers receive the projection without
amount columns, so a restricted column can never reach this text.
"""

from __future__ import annotations

import math
from decimal import Decimal

import pandas as pd

from smartbi.services.answer_blocks import _display_label
from smartbi.services.row_level_qa import _date_column, _format_fact_number, _measure_values
from smartbi.services.upload_ask.schema_card import present

_MAX_METRICS = 5
_MAX_MISSING = 5
_LANG = {"zh-CN": 0, "en-US": 1, "it-IT": 2}


def _decimal(value) -> Decimal:
    return Decimal(repr(float(value))) if not isinstance(value, (int, Decimal)) else Decimal(value)


def _precision(values: pd.Series) -> int:
    return 0 if bool((values.dropna() % 1 == 0).all()) else 2


def _metric_columns(frame: pd.DataFrame, roles: dict, date_col) -> list[str]:
    columns = []
    for col in frame.columns:
        role = roles.get(col, {})
        if col == date_col or role.get("is_time") or role.get("is_dimension"):
            continue
        series = frame[col]
        if pd.api.types.is_bool_dtype(series.dtype):
            continue
        if pd.api.types.is_numeric_dtype(series.dtype) or role.get("is_measure"):
            columns.append(col)
    return columns


def overview_upload_text(frame: pd.DataFrame, field_meta, locale: str) -> str | None:
    """Return the overview text, or None when the frame has no usable facts."""
    if frame is None or frame.empty or not len(frame.columns):
        return None
    lang = _LANG.get(locale, 0)
    roles = {f.get("original_name"): f for f in (field_meta or [])}
    rows, cols = len(frame), len(frame.columns)
    number = lambda value, unit="", precision=0: _format_fact_number(value, unit, precision, locale)  # noqa: E731
    lines = [(
        f"数据表共 {number(rows)} 行、{number(cols)} 列。",
        f"The table has {number(rows)} rows and {number(cols)} columns.",
        f"La tabella ha {number(rows)} righe e {number(cols)} colonne.",
    )[lang]]

    date_col, dates = _date_column(frame, field_meta, allow_missing=True)
    if dates is not None and dates.notna().any():
        start, end = dates.min().date().isoformat(), dates.max().date().isoformat()
        label = _display_label(date_col)
        lines.append((
            f"日期范围（{label}）：{start} 至 {end}。",
            f"Date range ({label}): {start} to {end}.",
            f"Intervallo di date ({label}): da {start} a {end}.",
        )[lang])

    totals = []
    for col in _metric_columns(frame, roles, date_col):
        measure = _measure_values(frame, col, roles, legacy=True)
        if measure.issue:
            continue
        values = measure.values.dropna()
        values = values[values.map(lambda v: math.isfinite(float(v)))]
        if values.empty:
            continue
        unit, precision = measure.unit, _precision(values)
        low, high = _decimal(values.min()), _decimal(values.max())
        label = _display_label(col)
        parts = []
        if unit != "%" and unit not in {"rate"} and "/" not in unit:
            parts.append((
                f"合计 {number(_decimal(values.sum()), unit, precision)}",
                f"total {number(_decimal(values.sum()), unit, precision)}",
                f"totale {number(_decimal(values.sum()), unit, precision)}",
            )[lang])
        parts.append((
            f"最小 {number(low, unit, precision)}，最大 {number(high, unit, precision)}",
            f"min {number(low, unit, precision)}, max {number(high, unit, precision)}",
            f"minimo {number(low, unit, precision)}, massimo {number(high, unit, precision)}",
        )[lang])
        totals.append(f"- {label}：{'，'.join(parts)}" if lang == 0 else f"- {label}: {', '.join(parts)}")
        if len(totals) == _MAX_METRICS:
            break
    if totals:
        lines.append(("主要数值列：", "Main numeric columns:", "Colonne numeriche principali:")[lang])
        lines.extend(totals)

    missing = []
    for col in frame.columns:
        count = int((~present(frame[col])).sum())
        if count:
            missing.append((col, count))
    if missing:
        shown = "、" if lang == 0 else "; "
        text = shown.join(
            f"{_display_label(col)} {number(count)}" for col, count in missing[:_MAX_MISSING])
        extra = len(missing) - _MAX_MISSING
        more = ((f"，另有 {extra} 列", f"; {extra} more columns", f"; altre {extra} colonne") if extra > 0
                else ("", "", ""))[lang]
        lines.append((
            f"缺失行数：{text}{more}。",
            f"Rows with missing values: {text}{more}.",
            f"Righe con valori mancanti: {text}{more}.",
        )[lang])
    else:
        lines.append(("各列均无缺失值。", "No column has missing values.", "Nessuna colonna ha valori mancanti.")[lang])
    return "\n".join(lines)
