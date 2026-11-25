"""Round 9 (M2): a result cut for display says so, gives the total of every group, and chart = text."""
import re
from unittest.mock import AsyncMock

import pytest

from tests import test_weimei_retest_r4 as wire
from tests.analysis_cache_fixtures import MemoryCache


def _fields(rows):
    return [(n, isinstance(rows[0][n], (int, float)), False, n == "日期") for n in rows[0]]


async def ask(monkeypatch, question, rows, plan, locale="zh-CN"):
    cache = MemoryCache()
    monkeypatch.setattr("common.smartbi_analysis_cache.get_cache", lambda: cache)
    monkeypatch.setattr("tests.test_weimei_retest_r4.FACTORY", "F006")
    monkeypatch.setattr("smartbi.services.template_rag.cosine_topk", AsyncMock(return_value=[]))
    plan = {"intent": "compute", "publish": "exact", **plan}
    _, done, prompts, _ = await wire.ask(monkeypatch, question, {71: (rows, _fields(rows))}, sheet_id="71",
                                         post=True, plans=[plan], answer="MODEL-PROSE", locale=locale)
    assert not prompts and "MODEL-PROSE" not in done["answer"]
    return done


def grouped(group, **extra):
    return {"group_by": [group], "metrics": [{"name": "合计", "func": "sum", "col": "产量"}],
            "sort_by": "合计", "descending": True, **extra}


PRODUCTS = [{"产品": f"产品{i:02}", "产量": 10 * i + 1} for i in range(1, 16)]   # 15 groups, 1 row each
PRODUCTS_TOTAL = sum(row["产量"] for row in PRODUCTS)                              # 1215


def chart_labels(done):
    option = done["charts"][0]["option"]
    axis = option.get("xAxis") or option.get("yAxis")
    axis = axis[0] if isinstance(axis, list) else axis
    return list(axis["data"])


def body_labels(done):
    return re.findall(r"产品=(\S+) =", done["answer"])


async def test_fifteen_groups_says_fifteen_shows_ten_and_totals_all(monkeypatch):
    done = await ask(monkeypatch, "各产品产量分别是多少", PRODUCTS, grouped("产品"))
    answer = done["answer"]
    assert "共 15 组" in answer and "展示前 10 组" in answer
    assert f"全部 15 组合计 = {PRODUCTS_TOTAL:,.2f}" in answer
    assert len(body_labels(done)) == 10
    assert sorted(chart_labels(done)) == sorted(body_labels(done)), "chart and text must show the same groups"


async def test_explicit_top_n_says_how_it_was_cut(monkeypatch):
    done = await ask(monkeypatch, "产量最高的前3个产品", PRODUCTS, grouped("产品", limit=3))
    assert "共 15 组" in done["answer"] and "展示前 3 组" in done["answer"] and "降序" in done["answer"]
    assert len(body_labels(done)) == 3 and body_labels(done)[0] == "产品15"


DAYS = [{"日期": f"2026-{10 + (i // 31):02}-{i % 31 + 1:02}", "产量": 100 - i} for i in range(40)]   # 40 days, falling


async def test_trend_is_in_time_order_capped_at_31_points_and_says_so(monkeypatch):
    done = await ask(monkeypatch, "最近产量趋势如何", DAYS, grouped("日期", sort_by="日期", descending=False))
    answer = done["answer"]
    labels = re.findall(r"日期=(\S+) =", answer)
    assert len(labels) == 31 and labels == sorted(labels), "time order, not value order"
    assert labels[0] == "2026-10-01"
    assert "共 40 组" in answer and "按时间顺序展示前 31 组" in answer
    assert chart_labels(done) == labels


async def test_short_trend_is_complete_and_has_no_cut_note(monkeypatch):
    done = await ask(monkeypatch, "最近产量趋势如何", DAYS[:12], grouped("日期", sort_by="日期", descending=False))
    labels = re.findall(r"日期=(\S+) =", done["answer"])
    assert len(labels) == 12 and labels == sorted(labels) and "展示前" not in done["answer"]


async def test_dates_ranked_by_value_stay_in_value_order_not_time_order(monkeypatch):
    days = [{"日期": f"2026-10-{i + 1:02}" if i < 31 else f"2026-11-{i - 30:02}", "产量": 10 + i} for i in range(40)]
    done = await ask(monkeypatch, "产量最高的日期排名", days, grouped("日期"))   # sort_by the metric, descending
    labels = re.findall(r"日期=(\S+) =", done["answer"])
    assert labels[0] == "2026-11-09" and labels == sorted(labels, reverse=True)[:len(labels)]


async def test_ranked_dates_with_ties_show_the_extreme_days_not_the_first_31(monkeypatch):
    # "which day was the peak, list all ties": 40 days, the peak (500) is reached on days 35 and 38.
    days = [{"日期": f"2026-10-{i + 1:02}" if i < 31 else f"2026-11-{i - 30:02}", "产量": 500 if i in (34, 37) else 10 + i}
            for i in range(40)]
    done = await ask(monkeypatch, "哪天产量最高，并列都列", days, grouped("日期", include_ties=True))
    labels = re.findall(r"日期=(\S+) =", done["answer"])
    assert sorted(labels[:2]) == ["2026-11-04", "2026-11-07"] and "500.00" in done["answer"]


async def test_detail_rows_say_how_many_matched_and_how_many_are_shown(monkeypatch):
    rows = [{"编号": f"R{i:03}", "产量": i} for i in range(120)]
    done = await ask(monkeypatch, "列出产量记录", rows, {"sort_by": "产量", "descending": True, "limit": 5})
    assert "命中 120 行，展示前 5 行" in done["answer"]


@pytest.mark.parametrize("locale,expected", [
    ("en-US", ("15 groups in total", "first 10", f"total of all 15 groups = {PRODUCTS_TOTAL:,.2f}")),
    ("it-IT", ("15 gruppi in totale", "primi 10", "totale di tutti i 15 gruppi")),
])
async def test_cut_note_in_every_language(monkeypatch, locale, expected):
    done = await ask(monkeypatch, "per prodotto", PRODUCTS, grouped("产品"), locale=locale)
    for part in expected:
        assert part in done["answer"], part
