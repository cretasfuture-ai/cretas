"""Offline POST/SSE regression for repeated dates in a selected upload."""
import json
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from tests.analysis_cache_fixtures import MemoryCache
from tests.test_general_analysis_answer_grounding import fields
from tests.test_weimei_retest_r4 import _clean_agg_cache, ask  # noqa: F401


FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "upload_daily_ask.json").read_text(encoding="utf-8"))
UPLOAD = 5301


@pytest.fixture
def source_rows():
    # The readback artifact retains margins, not individual rows. Reconstruct
    # three rows per day with both exact margins and no implied row-level truth.
    day_totals = {day: Decimal(value) for day, value in FIXTURE["byDay"].items()}
    code_totals = {code: Decimal(value) for code, value in FIXTURE["byCode"].items()}
    total = sum(day_totals.values())
    remaining = dict(code_totals)
    rows = []
    for index, (day, quantity) in enumerate(day_totals.items()):
        a, b = [(quantity * code_totals[code] / total).quantize(Decimal("0.01"))
                if index < len(day_totals) - 1 else remaining[code] for code in ("A01", "B01")]
        for code, value in zip(code_totals, (a, b, quantity - a - b)):
            remaining[code] -= value
            rows.append({"日期": day, "产品ID": code, "产品名称": f"Product {code}", "单位": "kg",
                         "产量": float(value), "良品数": 1, "来源主键": f"{day}-{code}"})
    assert len(rows) == FIXTURE["rows"] and all(value == 0 for value in remaining.values())
    return rows


async def post(monkeypatch, question, rows, **options):
    cache = MemoryCache()
    monkeypatch.setattr("common.smartbi_analysis_cache.get_cache", lambda: cache)
    monkeypatch.setattr("tests.test_weimei_retest_r4.FACTORY", "F006")
    monkeypatch.setattr("smartbi.services.template_rag.cosine_topk", AsyncMock(return_value=[]))
    return await ask(monkeypatch, question, {UPLOAD: (rows, fields(rows))}, sheet_id=str(UPLOAD), post=True, **options)


def assert_complete(events, done):
    assert done["success"] and not done.get("incomplete")
    assert [kind for kind, _ in events].count("done") == 1
    assert not any(kind == "error" for kind, _ in events)
    assert "".join(value for kind, value in events if kind == "chunk") == done["answer"]
    assert [value for kind, value in events if kind == "charts"] == ([done["charts"]] if done["charts"] else [])
    if done["charts"]:
        kinds = [kind for kind, _ in events]
        assert max(index for index, kind in enumerate(kinds) if kind == "chunk") < kinds.index("charts") < kinds.index("done")


def number(value, locale):
    text = f"{Decimal(value):,.2f}"
    return text.translate(str.maketrans(",.", ".,")) if locale == "it-IT" else text


@pytest.mark.parametrize("case", FIXTURE["questions"], ids=lambda case: f"{case['locale']}-{case['id']}")
async def test_f006_upload_post_sse(monkeypatch, source_rows, case):
    locale, qid = case["locale"], case["id"]
    events, done, prompts, planner = await post(
        monkeypatch, case["question"], source_rows, locale=locale, answer=case["recordedBody"],
        complete=case["complete"], plans=[{"intent": "no_metric", "missing": "蒸汽压力"}] if qid == "Q5" else None,
    )
    assert_complete(events, done)
    answer = done["answer"]
    assert "key findings" not in answer.lower() and "关键发现" not in answer

    if qid == "Q5":
        assert {"zh-CN": "没有", "en-US": "does not", "it-IT": "non contiene"}[locale] in answer
        assert any(name in answer for name in ("蒸汽压力", "steam pressure", "pressione del vapore"))
        assert not done["charts"]
        return

    assert not prompts and not planner and done["source"] == "upload_daily_rollup"
    assert {"zh-CN": "产量", "en-US": "Production", "it-IT": "Produzione"}[locale] in answer
    if qid == "Q1":
        assert f"{number('35640', locale)} kg" in answer
        [chart] = done["charts"]
        assert sum(chart["option"]["series"][0]["data"]) == pytest.approx(35640)
    elif qid == "Q2":
        for code, value in FIXTURE["byCode"].items():
            assert f"{code}: {number(value, locale)} kg" in answer
        assert "%" not in answer and "良品" not in answer
        [chart] = done["charts"]
        assert chart["option"]["xAxis"]["data"] == list(FIXTURE["byCode"])
        assert chart["option"]["series"][0]["data"] == [float(value) for value in FIXTURE["byCode"].values()]
    elif qid == "Q3":
        assert f"{number('416.10', locale)} kg" in answer
        assert f"{number('376.32', locale)} kg" in answer
        for word in {"zh-CN": ("最高", "最低", "10 天并列"), "en-US": ("Highest", "Lowest", "10 days tied"),
                     "it-IT": ("Massimo", "Minimo", "10 giorni a pari merito")}[locale]:
            assert word in answer
        assert answer.count({"zh-CN": "10 天并列", "en-US": "10 days tied", "it-IT": "10 giorni a pari merito"}[locale]) == 2
        for date in ("2026-08-08", "2026-08-15", "2026-11-05"):
            assert date in answer
        [chart] = done["charts"]
        assert chart["option"]["xAxis"]["data"] == list(FIXTURE["byDay"])
        assert chart["option"]["series"][0]["data"] == [float(value) for value in FIXTURE["byDay"].values()]
    else:
        observed, caveat = answer.split("\n", 1)
        assert "2026-08-08" in observed and f"{number('376.32', locale)} kg" in observed
        threshold, cause = {"zh-CN": ("阈值", "原因"), "en-US": ("threshold", "cause"),
                            "it-IT": ("soglia", "causa")}[locale]
        assert threshold in caveat and cause in caveat
        assert not any(word in answer for word in ("未发现异常", "no anomalies", "nessuna anomalia"))


@pytest.mark.parametrize("locale,question,average,maximum", [
    ("zh-CN", "2026年11月的「出货数量」日均和日最高是多少？", "日均出货数量：7.50", "日最高出货数量：10.00"),
    ("en-US", "What were the daily average and maximum for «出货数量» in November 2026?", "7.50", "10.00"),
    ("it-IT", "Quali sono la media e il massimo giornalieri di «出货数量» a novembre 2026?", "7,50", "10,00"),
])
async def test_daily_mean_max_and_incomplete_month_use_detail_rows(monkeypatch, locale, question, average, maximum):
    rows = [{"日期": day, "箱号": code, "出货数量": amount} for day, code, amount in [
        ("2026-10-31", "A", 100), ("2026-11-03T08:15:03Z", "A", 7), ("2026/11/3", "B", 3),
        ("2026-11-09", "A", 3), ("2026-11-09", "B", 2), ("2026-11-03", "Subtotal", 999),
        (None, "A", 999), ("合计", "total", 999), ("2026-12-01", "A", 100),
    ]]
    events, done, prompts, planner = await post(monkeypatch, question, rows, locale=locale)
    assert_complete(events, done)
    assert not prompts and not planner
    assert average in done["answer"] and maximum in done["answer"]
    assert all(day in done["answer"] for day in ("2026-11-03", "2026-11-09"))
    assert all(day not in done["answer"] for day in ("2026-11-01", "2026-11-30", "2026-12-01"))
    [chart] = done["charts"]
    assert chart["option"]["xAxis"]["data"] == ["2026-11-03", "2026-11-09"]
    assert chart["option"]["series"][0]["data"] == [10.0, 5.0]


@pytest.mark.parametrize("with_formula", [True, False])
async def test_rates_recompute_from_paired_components_or_do_not_report(monkeypatch, with_formula):
    metric = "合格率(合格件数/抽检件数)" if with_formula else "合格率"
    rows = [{"日期": day, metric: recorded_rate, "合格件数": good, "抽检件数": inspected}
            for day, recorded_rate, good, inspected in [
                ("2026-11-03", 1.0, 1, 1), ("2026-11-03", 0.1, 10, 100),
                ("2026-11-09", 0.4, 12, 30), ("2026-11-09", 0.4, 8, 20), ("2026-11-12", 0.0, 0, 0),
            ]]
    events, done, prompts, planner = await post(monkeypatch, f"「{metric}」日均、日最高和日最低是多少？", rows)
    assert_complete(events, done)
    assert not prompts and not planner
    answer = done["answer"]
    if not with_formula:
        assert "分子和分母" in answer and "%" not in answer and not done["charts"]
        return
    assert "20.53%" in answer and "40.00%（2026-11-09）" in answer and "10.89%（2026-11-03）" in answer
    assert "2026-11-12" not in answer
    [chart] = done["charts"]
    assert chart["option"]["yAxis"]["name"] == "%"
    assert chart["option"]["series"][0]["data"] == pytest.approx([100 * 11 / 101, 40])


async def test_large_ties_count_all_days_even_when_dates_are_not_listed(monkeypatch):
    rows = [{"日期": (date(2026, 11, 1) + timedelta(days=day)).isoformat(), "重量kg": value}
            for day in range(21) for value in (0.1, 0.2)]
    events, done, prompts, planner = await post(monkeypatch, "哪天的「重量kg」最高？", rows)
    assert_complete(events, done)
    assert not prompts and not planner
    assert "0.30 kg（共 21 天并列）" in done["answer"]
    assert len(done["charts"][0]["option"]["series"][0]["data"]) == 21


async def test_group_share_uses_exact_total_and_preserves_identifiers(monkeypatch):
    rows = [{"Part ID": code, "Shipment Quantity": value} for code, value in [("0042", 6), ("0042", 3), ("5100", 6), ("Total", 15)]]
    events, done, prompts, planner = await post(
        monkeypatch, "Sum «Shipment Quantity» by «Part ID» and report the share.", rows, locale="en-US",
    )
    assert_complete(events, done)
    assert not prompts and not planner
    assert "0042: 9.00 (60.00%)" in done["answer"] and "5100: 6.00 (40.00%)" in done["answer"]
    assert "Total: 15" not in done["answer"]


@pytest.mark.parametrize("question,expected", [
    ("Totale di Shipment Quantity", ("25,00",)),
    ("Somma «Shipment Quantity» per «日期»", ("2026-11-03: 15,00", "2026-11-08: 10,00")),
])
async def test_simple_unquoted_total_or_grouping_by_date(monkeypatch, question, expected):
    rows = [{"日期": day, "Shipment Quantity": amount}
            for day, amount in [("2026-11-03", 8), ("2026-11-03", 7), ("2026-11-08", 10)]]
    events, done, prompts, planner = await post(monkeypatch, question, rows, locale="it-IT")
    assert_complete(events, done)
    assert not prompts and not planner
    assert all(value in done["answer"] for value in expected)


async def test_mixed_units_do_not_produce_totals_or_charts(monkeypatch):
    rows = [{"日期": "2026-11-03", "产量": 10, "单位": unit} for unit in ("kg", "box")]
    events, done, prompts, planner = await post(monkeypatch, "「产量」日最大是多少？", rows)
    assert_complete(events, done)
    assert not prompts and not planner
    assert "单位不一致" in done["answer"] and "20" not in done["answer"] and not done["charts"]


@pytest.mark.parametrize("question,metric,extra", [
    ("Which day had the highest «Temperature»?", "Temperature", {}),
    ("Which day had the highest «Cumulative Production»?", "Cumulative Production", {}),
    ("What was the highest daily «Shipment Quantity» for the last week?", "Shipment Quantity", {}),
    ("Was total production on 2026-11-03 anomalous?", "产量", {"异常阈值": 150}),
])
async def test_outside_rollup_scope_preserves_existing_path(monkeypatch, question, metric, extra):
    rows = [{"日期": "2026-11-03", metric: n, **extra} for n in (80, 120)]
    _, done, prompts, planner = await post(
        monkeypatch, question, rows, locale="en-US", answer="The source observations are available.",
    )
    assert done.get("source") != "upload_daily_rollup" and prompts and planner
    assert done["answer"] == "The source observations are available."
