"""Shanghai calendar windows for relative-time questions on native sources.

The Blacklake path resolves 上周/本周 in ``configured_blacklake_ask``.  This
module reuses its token sets and the same Shanghai business clock so both
paths agree on what "last week" means; it only adds the day-level window the
month-granular native sources lacked.  ``resolve_period`` is deliberately left
untouched: the Blacklake path calls it with the raw question.
"""
from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Any, Mapping, Optional

import pandas as pd

from smartbi.services import external_production as snapshots
from .configured_blacklake_ask import _LAST_WEEK, _THIS_WEEK

WINDOW_KEY = "dayWindow"
_LAST_MONTH = ("上个月", "上月")
_THIS_MONTH = ("本月", "这个月")
_YESTERDAY = ("昨天", "昨日")
_CN_DIGITS = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
_RECENT_DAYS = re.compile(r"(?:最近|近|过去)\s*(\d{1,3}|[一二两三四五六七八九十])\s*天")
_TOKEN = re.compile("|".join(
    re.escape(t) for t in sorted({*_LAST_WEEK, *_THIS_WEEK, *_LAST_MONTH, *_THIS_MONTH, *_YESTERDAY}, key=len, reverse=True)
))
MULTIPLE = "问题包含多个不明确期间，请明确一个期间"


def window_of(scope: Mapping[str, Any] | None) -> Optional[tuple[date, date]]:
    value = (scope or {}).get(WINDOW_KEY)
    if not value:
        return None
    return date.fromisoformat(value[0]), date.fromisoformat(value[1])


def label(start: date, end: date) -> str:
    return f"{start.isoformat()} 至 {end.isoformat()}"


def _bounds(token: str, today: date) -> tuple[date, date]:
    monday = today - timedelta(days=today.weekday())
    if token in _LAST_WEEK:
        return monday - timedelta(days=7), monday - timedelta(days=1)
    if token in _THIS_WEEK:
        return monday, today
    if token in _YESTERDAY:
        return today - timedelta(days=1), today - timedelta(days=1)
    if token in _THIS_MONTH:
        return today.replace(day=1), today
    last_day_prev = today.replace(day=1) - timedelta(days=1)
    return last_day_prev.replace(day=1), last_day_prev


def strip(question: str) -> str:
    """Question without the tokens this module owns (for the legacy resolver)."""
    return _RECENT_DAYS.sub(" ", _TOKEN.sub(" ", question))


def resolve(question: str, scope: Mapping[str, Any], today: Optional[date] = None
            ) -> tuple[dict[str, Any], Optional[str]]:
    """Return ``scope`` plus the day window named in ``question``.

    No token: the scope is returned unchanged (a saved window carries over to
    bare follow-ups).  Several tokens: fail closed.
    """
    tokens = _TOKEN.findall(question)
    recent = _RECENT_DAYS.findall(question)
    if not tokens and not recent:
        return dict(scope), None
    if len(tokens) + len(recent) > 1:
        return dict(scope), MULTIPLE
    today = today or snapshots.business_today()
    if recent:
        raw = recent[0]
        count = int(raw) if raw.isdigit() else _CN_DIGITS[raw]
        if not 1 <= count <= 366:
            return dict(scope), "近期天数需在 1 至 366 天之间"
        start, end = today - timedelta(days=count - 1), today
    else:
        start, end = _bounds(tokens[0], today)
    result = dict(scope)
    result[WINDOW_KEY] = [start.isoformat(), end.isoformat()]
    if start.year == end.year:
        result.update(year=start.year, period_type="month_range", start_month=start.month, end_month=end.month)
    else:
        result.update(period_type="all", start_month=1, end_month=12)
    return result, None


def has_token(question: str) -> bool:
    return bool(_TOKEN.search(question) or _RECENT_DAYS.search(question))


def finish(question: str, window_scope: Mapping[str, Any], natural_scope: Mapping[str, Any]
           ) -> tuple[dict[str, Any], Optional[str]]:
    """Reconcile the legacy resolver's output with the window just resolved."""
    if natural_scope == window_scope:
        return dict(natural_scope), None
    if has_token(question):
        return dict(natural_scope), MULTIPLE
    # A new year/month phrase replaces a window saved by an earlier turn.
    return clear(natural_scope), None


def clear(scope: Mapping[str, Any]) -> dict[str, Any]:
    result = dict(scope)
    result.pop(WINDOW_KEY, None)
    return result


def apply_to_frame(frame: pd.DataFrame, start: date, end: date) -> pd.DataFrame:
    """Keep rows dated inside the window; a dated frame never falls back to all history."""
    if "日期" not in frame.columns:
        return frame
    days = pd.to_datetime(frame["日期"], errors="coerce").dt.date
    return frame.loc[days.notna() & (days >= start) & (days <= end)].copy()


def opening(start: date, end: date, locale: str) -> str:
    span = label(start, end)
    if locale == "en-US":
        return f"Period: {start.isoformat()} to {end.isoformat()} (Shanghai time)."
    if locale == "it-IT":
        return f"Periodo: dal {start.isoformat()} al {end.isoformat()} (ora di Shanghai)."
    return f"统计期间：{span}（上海时区）。"


def empty_answer(start: date, end: date, locale: str) -> str:
    if locale == "en-US":
        return f"{opening(start, end, locale)} There are no records for this period."
    if locale == "it-IT":
        return f"{opening(start, end, locale)} Nessuna registrazione per questo periodo."
    return f"{opening(start, end, locale)}该期间没有记录。"
