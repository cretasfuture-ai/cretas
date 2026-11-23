"""Native (non-Blacklake) question path: relative periods use Shanghai calendar windows.

Real FastAPI route + real recommendation/engine/planner-rule code.  Only the
data source (``sources.load`` rows) and the LLM chain are replaced.
"""
import json
from datetime import date

import pandas as pd
import pytest
from httpx import ASGITransport, AsyncClient

from common.smartbi_analysis_cache import fingerprint
from smartbi.api import financial_dashboard as api
from smartbi.services import external_production as snapshots
from smartbi.services.factory_charts import conversation, conversation_store, native_period, ranking, sources
from smartbi.services.factory_charts import finance_sources, operational_sources, captured_sources, trusted_business_sources
from smartbi.services.factory_charts.engine import Dataset
from .test_detail_api import app_for, clean_details  # noqa: F401  (autouse deterministic detail store)

TODAY = date(2026, 11, 23)  # Monday; last week = 2026-11-16 .. 2026-11-22
ROWS = [  # (day, quantity): before / inside last week / this week
    ("2026-11-10", 100), ("2026-11-16", 10), ("2026-11-18", 20), ("2026-11-22", 30), ("2026-11-23", 1000),
]


@pytest.fixture(autouse=True)
def harness(monkeypatch):
    async def native_factory(_factory_id):
        return False

    monkeypatch.setattr("smartbi.services.external_production.has_configured_blacklake", native_factory)
    monkeypatch.setattr(snapshots, "business_today", lambda: TODAY)
    old = conversation_store.set_store_for_tests(conversation_store.MemoryConversationStore())
    state = {"rows": list(ROWS), "plan_versions": [], "rank_versions": [], "model_calls": 0}

    async def load(_factory, request, _can_price, auth_request=None):
        frame = pd.DataFrame([{"日期": d, "来源主键": f"b{i}-{p}", "批次": f"B{i}-{p}", "产品ID": p, "产品": f"演示产品{p}",
                               "单位": "袋", "产量": q // 2} for i, (d, q) in enumerate(state["rows"]) for p in "AB"])
        return [Dataset(frame, "production · 已完成生产批次")], [], []

    async def empty(*_a, **_k):
        return [], [], []

    async def allowed(*_a):
        return True

    monkeypatch.setattr(sources, "load", load)
    for adapter in (finance_sources, operational_sources, captured_sources, trusted_business_sources):
        monkeypatch.setattr(adapter, "load", empty)
    monkeypatch.setattr("smartbi.services.factory_charts.finance_auth.full_factory_finance_access", allowed)

    async def provider(_slot, payload, **kwargs):
        state["model_calls"] += 1
        body = json.loads(payload["messages"][1]["content"])
        content = json.dumps({"selected_ids": [body["catalog"][0]["id"]]})
        return {"choices": [{"message": {"content": content}}]}

    monkeypatch.setattr("common.llm_router.call_chain", provider)
    real_plan, real_rank = conversation.plan, ranking.rank

    async def spy_plan(*args, **kwargs):
        state["plan_versions"].append(kwargs.get("data_version"))
        return await real_plan(*args, **kwargs)

    async def spy_rank(*args, **kwargs):
        state["rank_versions"].append(kwargs.get("data_version"))
        return await real_rank(*args, **kwargs)

    monkeypatch.setattr(conversation, "plan", spy_plan)
    monkeypatch.setattr(ranking, "rank", spy_rank)
    yield state
    conversation_store.set_store_for_tests(old)


async def ask(question, **extra):
    async with AsyncClient(transport=ASGITransport(app=app_for()), base_url="http://test") as client:
        response = await client.post("/factory-analysis", json={"question": question, **extra})
    assert response.status_code == 200, response.text
    return response.json()["data"]


@pytest.mark.asyncio
async def test_last_week_counts_only_rows_inside_the_shanghai_week(harness):
    data = await ask("上周各产品产量多少")
    assert data["status"] == "answered", data
    assert data["answer"].startswith("统计期间：2026-11-16 至 2026-11-22")
    assert "60袋" in data["answer"], data["answer"]
    assert "1,160" not in data["answer"] and "1160" not in data["answer"]
    assert data["period"]["startDate"] == "2026-11-16" and data["period"]["endDate"] == "2026-11-22"
    assert harness["model_calls"] >= 1


@pytest.mark.asyncio
async def test_empty_window_says_no_records_and_never_widens_to_history(harness):
    harness["rows"] = [("2026-10-18", 880), ("2026-10-10", 534)]
    data = await ask("上周各产品产量多少")
    assert data["status"] == "unavailable"
    assert "2026-11-16 至 2026-11-22" in data["answer"] and "该期间没有记录" in data["answer"]
    assert "1,413" not in data["answer"] and "880" not in data["answer"] and "袋" not in data["answer"]
    assert data["recommendations"] == []


@pytest.mark.asyncio
async def test_question_without_time_word_keeps_all_history(harness):
    data = await ask("各产品产量多少")
    assert data["status"] == "answered", data
    assert "统计期间" not in data["answer"]
    assert "1,160袋" in data["answer"], data["answer"]
    assert "startDate" not in data["period"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("question", "expected_total", "window"), [
    ("本周产量多少", "1,000袋", "2026-11-23 至 2026-11-23"),
    ("昨天产量多少", "30袋", "2026-11-22 至 2026-11-22"),
    ("近7天产量多少", "1,050袋", "2026-11-17 至 2026-11-23"),
])
async def test_other_relative_words_use_their_own_window(harness, question, expected_total, window):
    data = await ask(question)
    assert data["status"] == "answered", data
    assert data["answer"].startswith(f"统计期间：{window}"), data["answer"]
    assert expected_total in data["answer"], data["answer"]


@pytest.mark.asyncio
async def test_last_and_this_month_use_the_calendar_month(harness):
    harness["rows"] = [("2026-10-31", 4), ("2026-11-01", 6), ("2026-11-23", 10), ("2026-12-01", 98)]
    this_month = await ask("本月产量多少")
    assert this_month["answer"].startswith("统计期间：2026-11-01 至 2026-11-23")
    assert "16袋" in this_month["answer"], this_month["answer"]
    last_month = await ask("上个月产量多少")
    assert last_month["answer"].startswith("统计期间：2026-10-01 至 2026-10-31")
    assert "4袋" in last_month["answer"], last_month["answer"]


@pytest.mark.asyncio
async def test_two_periods_do_not_share_cache_keys_and_same_period_does(harness):
    await ask("上周各产品产量多少")
    await ask("本周各产品产量多少")
    await ask("上周各产品产量多少")
    rank, plan = harness["rank_versions"], harness["plan_versions"]
    # Every window gets its own fingerprint; the repeated window reproduces its key.
    assert len({fingerprint(v) for v in rank if v.get("start_date")}) == 2
    last_week_keys = {fingerprint(v) for v in plan if v["scope"].get("dayWindow") == ["2026-11-16", "2026-11-22"]}
    this_week_keys = {fingerprint(v) for v in plan if v["scope"].get("dayWindow") == ["2026-11-23", "2026-11-23"]}
    assert len(last_week_keys) == 1 and len(this_week_keys) == 1 and last_week_keys.isdisjoint(this_week_keys)


@pytest.mark.asyncio
async def test_follow_up_keeps_window_and_new_year_word_replaces_it(harness):
    first = await ask("上周各产品产量多少")
    follow = await ask("再看一次", contextId=first["contextId"])
    assert follow["answer"].startswith("统计期间：2026-11-16 至 2026-11-22")
    widened = await ask("看今年产量", contextId=first["contextId"])
    assert "统计期间" not in widened["answer"], widened["answer"]


@pytest.mark.asyncio
async def test_two_relative_words_fail_closed(harness):
    data = await ask("上周和本周产量对比")
    assert data["status"] == "clarification"
    assert "多个不明确期间" in data["answer"]


def test_week_boundaries_are_monday_to_sunday():
    scope, error = native_period.resolve("上周", {"year": 2026, "period_type": "all", "start_month": 1, "end_month": 12},
                                         today=date(2026, 11, 29))  # Sunday
    assert error is None and scope["dayWindow"] == ["2026-11-16", "2026-11-22"]
    scope, _ = native_period.resolve("上周", {"year": 2026}, today=date(2026, 1, 1))  # crosses the year
    assert scope["dayWindow"] == ["2025-12-22", "2025-12-28"]


@pytest.mark.asyncio
async def test_window_with_rows_but_too_few_for_a_chart_is_not_reported_as_empty(harness, monkeypatch):
    harness["rows"] = [("2026-11-18", 20)]
    async def one_row(_factory, request, _can_price, auth_request=None):
        frame = pd.DataFrame([{"日期": "2026-11-18", "来源主键": "b1", "批次": "B1", "产品ID": "A",
                               "产品": "演示产品A", "单位": "袋", "产量": 20}])
        return [Dataset(frame, "production · 已完成生产批次")], [], []
    monkeypatch.setattr(sources, "load", one_row)
    data = await ask("上周产量多少")
    assert "该期间没有记录" not in data["answer"], data["answer"]
