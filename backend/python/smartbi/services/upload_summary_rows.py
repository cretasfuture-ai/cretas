"""Total/subtotal rows of an uploaded table: one recognition, one removal, one wording.

Every calculation entry asks ``detail_view`` and computes on ``view.frame`` only. The original frame is for
two cases and nothing else: listing the original rows, and an explicit positive equality filter on a total row.

Recognition (all on the original table, in this order):
1. rows registered as subtotals, plus positions carried by a restricted projection in attrs["summary_positions"];
2. a text cell that is a total label (chart_facts.is_summary_label: width/space/colon/unit-note normalised);
   a column whose every non-empty value is the same label (a "口径=汇总" column) says nothing about rows;
3. "甲小计" style labels, but only when the row's numbers equal the sum of a segment of the rows right above it;
4. a row with every text cell empty whose numeric cells each equal the sum of the other rows.
A table where an additive column still has a value equal to half of its column total is reported as
"possibly contains total rows, not removed" (schema_card.has_suspected_subtotal), never silently.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

import numpy as np
import pandas as pd

from smartbi.services.insights.chart_facts import is_summary_label, named_total_label

_LANGS = {"zh-CN": 0, "en-US": 1, "it-IT": 2}
# Only these operators ask for the total row itself; != / not in / > never do.
POSITIVE_OPERATORS = {"==", "in", "contains"}


@dataclass(frozen=True)
class DetailView:
    frame: pd.DataFrame
    removed: int = 0
    suspected: bool = False


def _number(value):
    if value is None or isinstance(value, bool):
        return None
    raw = str(value).strip().replace(",", "") if not isinstance(value, (int, float, Decimal)) else repr(value)
    try:
        number = Decimal(raw)
    except InvalidOperation:
        return None
    return number if number.is_finite() else None


def _blank(value) -> bool:
    return value is None or (isinstance(value, float) and value != value) or (isinstance(value, str) and not value.strip())


def _numeric_columns(frame: pd.DataFrame) -> list:
    columns = []
    for name in frame.columns:
        values = [v for v in frame[name].tolist() if not _blank(v)]
        numbers = [v for v in values if _number(v) is not None]
        if numbers and len(numbers) * 2 >= len(values):
            columns.append(name)
    return columns


def _label_rows(frame: pd.DataFrame) -> np.ndarray:
    marked = np.zeros(len(frame), dtype=bool)
    for name in frame.columns:
        values = frame[name].tolist()
        labelled = [bool(is_summary_label(v)) for v in values]
        filled = [str(v).strip() for v in values if not _blank(v)]
        if sum(labelled) >= 2 and len(set(filled)) == 1 and all(is_summary_label(v) for v in filled):
            continue  # the whole column is one such value, e.g. 口径=汇总
        marked |= np.array(labelled, dtype=bool)
    return marked


def _arithmetic_rows(frame: pd.DataFrame, marked: np.ndarray) -> np.ndarray:
    """Rows named like a subtotal or left blank that really are the sum of other rows."""
    result = marked.copy()
    numeric = _numeric_columns(frame)
    if not numeric or len(frame) < 2:
        return result
    texts = [c for c in frame.columns if c not in numeric]
    cells = {c: [_number(v) for v in frame[c].tolist()] for c in numeric}
    for i in range(len(frame)):
        if result[i]:
            continue
        valued = [c for c in numeric if cells[c][i] is not None]
        if not valued:
            continue
        row_text = [frame[c].iloc[i] for c in texts]
        named = any(named_total_label(v) for v in row_text)
        blank = bool(texts) and all(_blank(v) for v in row_text)
        if not (named or blank):
            continue
        if named:
            above = [j for j in range(i - 1, -1, -1) if not result[j]]
            sums = {c: Decimal(0) for c in valued}
            for j in above:
                for c in valued:
                    sums[c] += cells[c][j] or 0
                if all(sums[c] == cells[c][i] for c in valued):
                    result[i] = True
                    break
        else:
            others = [j for j in range(len(frame)) if j != i and not result[j]]
            if others and all(sum((cells[c][j] or Decimal(0) for j in others), Decimal(0)) == cells[c][i] for c in valued):
                result[i] = True
    return result


def _card(frame: pd.DataFrame, field_meta):
    from smartbi.services.upload_ask.schema_card import build_card

    try:
        return build_card(frame, [f for f in field_meta or () if f.get("original_name")], version="overview"), False
    except (ValueError, KeyError):
        return None, True


def summary_mask(frame: pd.DataFrame, field_meta=None) -> tuple[np.ndarray, bool]:
    """(positional mask of total rows, whether the column classification failed and only labels were used)."""
    if frame is None or frame.empty or not len(frame.columns) or frame.attrs.get("summary_removed") is not None:
        return np.zeros(0 if frame is None else len(frame), dtype=bool), False
    card, failed = _card(frame, field_meta)
    marked = _label_rows(frame)
    if card:
        for position in card.subtotal_positions:
            marked[position] = True
    for position in frame.attrs.get("summary_positions") or ():
        marked[position] = True
    return _arithmetic_rows(frame, marked), failed


def _suspected(frame: pd.DataFrame, field_meta) -> bool:
    from smartbi.services.upload_ask.schema_card import has_suspected_subtotal

    card, _ = _card(frame, field_meta)
    measures = ([c.name for c in card.columns if c.role == "measure" and c.additive] if card
                else _numeric_columns(frame))
    return bool(measures) and has_suspected_subtotal(frame, measures)


def detail_view(frame: pd.DataFrame, field_meta=None) -> DetailView:
    """The detail rows and what was removed. A frame that is already a detail view comes back unchanged."""
    if frame is None or frame.empty or not len(frame.columns) or frame.attrs.get("summary_removed") is not None:
        return DetailView(frame)
    mask, failed = summary_mask(frame, field_meta)
    removed = int(mask.sum())
    if not removed:
        return DetailView(frame, 0, failed or _suspected(frame, field_meta))
    detail = frame.iloc[np.flatnonzero(~mask)]
    # Positions in the original table no longer apply to the rows that are left.
    detail.attrs = {**frame.attrs, "summary_positions": (), "summary_removed": removed}
    return DetailView(detail, removed, failed or _suspected(detail, field_meta))


def names_summary_label(filters) -> bool:
    """True when a positive filter asks for the total row itself: ==, in or contains a total label."""
    def walk(value):
        if isinstance(value, (list, tuple, set, frozenset)):
            return any(walk(item) for item in value)
        if isinstance(value, dict):
            return any(walk(item) for item in value.values())
        return is_summary_label(value)

    for item in filters or ():
        op, value = (item[1], item[2]) if isinstance(item, tuple) else (item.get("op"), item.get("value"))
        if op in POSITIVE_OPERATORS and walk(value):
            return True
    return False


def _plural(n: int, one: str, many: str) -> str:
    return one if n == 1 else many


def summary_removed_text(n: int, locale: str) -> str:
    from smartbi.services.row_level_qa import _format_fact_number

    number = _format_fact_number(n, "", 0, locale)
    return (
        f"表中有 {number} 行合计/小计行，已不计入统计。",
        _plural(n, f"The table has {number} total/subtotal row, left out of the figures.",
                f"The table has {number} total/subtotal rows, left out of the figures."),
        _plural(n, f"La tabella ha {number} riga di totale/subtotale, esclusa dai valori.",
                f"La tabella ha {number} righe di totale/subtotale, escluse dai valori."),
    )[_LANGS.get(locale, 0)]


def summary_suspected_text(locale: str) -> str:
    return (
        "表中可能有合计行，未剔除。",
        "The table may contain total rows; they were not removed.",
        "La tabella potrebbe contenere righe di totale; non sono state rimosse.",
    )[_LANGS.get(locale, 0)]


def summary_in_listing_text(n: int, locale: str) -> str:
    from smartbi.services.row_level_qa import _format_fact_number

    number = _format_fact_number(n, "", 0, locale)
    return (
        f"命中的行里含 {number} 行合计/小计行，列表未剔除。",
        _plural(n, f"The matched rows include {number} total/subtotal row; the listing does not remove it.",
                f"The matched rows include {number} total/subtotal rows; the listing does not remove them."),
        _plural(n, f"Le righe selezionate includono {number} riga di totale/subtotale; l'elenco non la rimuove.",
                f"Le righe selezionate includono {number} righe di totale/subtotale; l'elenco non le rimuove."),
    )[_LANGS.get(locale, 0)]


def no_detail_text(n: int, locale: str) -> str:
    from smartbi.services.row_level_qa import _format_fact_number

    number = _format_fact_number(n, "", 0, locale)
    return (
        f"表中只有 {number} 行合计/小计行，没有明细行，无法统计。",
        _plural(n, f"The table has only {number} total/subtotal row and no detail rows, so nothing can be calculated.",
                f"The table has only {number} total/subtotal rows and no detail rows, so nothing can be calculated."),
        f"La tabella contiene solo {number} righe di totale/subtotale e nessuna riga di dettaglio: nulla da calcolare.",
    )[_LANGS.get(locale, 0)]


def summary_note_text(removed: int, suspected: bool, locale: str) -> str:
    """The one note of a calculation: what was left out, and whether a total row may still be inside."""
    return "\n".join(part for part in (
        summary_removed_text(removed, locale) if removed else "",
        summary_suspected_text(locale) if suspected else "",
    ) if part)
