"""LSM-ASK-1125: defect summaries list only non-zero entries; yield answers share the cost page's reading."""
from datetime import date, datetime, timezone
from decimal import Decimal
import re
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient

from smartbi.api import factory_production_gold
from smartbi.services import external_production
from smartbi.services.external_production import ExternalCost
from . import blacklake_ask, blacklake_yield
from .cost_scope import FULL, CostScope
from .test_blacklake_production import FACTORY, PERIOD, PREFIX, _ask, _report, _QUESTIONS, blacklake_app  # noqa: F401

_HAN = re.compile(r"[一-鿿]")
OLD_REFUSAL = "黑湖数据不含投入量，无法计算出成率。"
SNAPSHOT = datetime(2026, 11, 23, 0, 1, tzinfo=timezone.utc)


# ── defect summary (pure function) ──────────────────────────────────────────

def _summary(rows, *, kind="process", metric="defects", locale="zh-CN", period="11 月"):
    intent = blacklake_ask.ReportQuestion(kind, metric)
    return blacklake_ask._defect_summary(intent, rows, period, locale, lambda label: label)


def _pts(**values):
    return [{"label": label, "value": value} for label, value in values.items()]


def test_three_states_are_counted_not_merged():
    text = _summary({"KG": _pts(切配=0, 蒸煮=2.5, 包装=None, 腌制=0, 装箱=7)})
    first, *rest = text.splitlines()
    assert "共 5 个分项，2 项有不良" in first and "装箱（7.00 KG）" in first
    assert rest[0] == "KG：装箱 7.00 KG；蒸煮 2.50 KG。"  # Non-zero only, descending.
    assert "另有 1 项没有可用的报工数据，未计入「为 0」。" in rest
    assert rest[-1] == "其余 2 项为 0。"  # None is not folded into the zeros.
    assert "切配" not in text and "包装" not in text and "腌制" not in text


def test_all_zero_says_so_and_lists_nothing():
    text = _summary({"KG": _pts(切配=0, 蒸煮=0)})
    assert text == "11 月各工序不良数量全部为 0（共 2 项）。"


def test_no_data_at_all_is_not_reported_as_zero():
    text = _summary({"KG": _pts(切配=None)}, metric="defect_rate")
    assert "全部为 0" not in text and "没有可用的报工数据，无法计算" in text


def test_units_stay_separate_and_each_group_is_descending():
    text = _summary({"KG": _pts(甲=1, 乙=9), "盒": _pts(丙=3, 丁=40)})
    lines = text.splitlines()
    assert "KG组 乙（9.00 KG）" in lines[0] and "盒组 丁（40 盒）" in lines[0]
    assert lines[1] == "KG：乙 9.00 KG；甲 1.00 KG。" and lines[2] == "盒：丁 40 盒；丙 3 盒。"


@pytest.mark.parametrize("locale", ("en-US", "it-IT"))
def test_defect_summary_is_localized(locale):
    text = _summary({"KG": _pts(a=0, b=2, c=None, d=0)}, locale=locale, period="")
    assert not _HAN.search(text), text
    assert "1 of 4" in text and "The other 2 entries are 0." in text if locale == "en-US" else (
        "1 voce su 4 presenta" in text and "Le altre 2 voci sono 0." in text)
    assert ("not counted as 0" in text) if locale == "en-US" else ("non è conteggiata come 0" in text)


def test_finished_daily_all_zero_rate_says_so():
    text = _summary({"KG": _pts(**{"2026-11-01": 0, "2026-11-02": 0})}, kind="finished", metric="defect_rate")
    assert text == "11 月成品入库每日不良率全部为 0（共 2 项）。"


@pytest.mark.asyncio
async def test_all_zero_defects_through_the_ask_entry(blacklake_app):
    app, rows, _, _ = blacklake_app
    for row in rows:
        row["defect_qty"] = Decimal(0)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        data = await _ask(client, _QUESTIONS[4], **PERIOD)
    assert data["answer"].startswith("11 月各工序不良数量全部为 0")
    assert "KG：" not in data["answer"] and data["status"] == "answered"


# ── yield ───────────────────────────────────────────────────────────────────

def _order(code, product, unit="KG", qty=8):
    return {"work_order_code": code, "cost_date": date(2026, 11, 3), "product_code": product,
            "product_name": f"产品{product}", "output_unit": unit, "output_qty": Decimal(qty),
            "material_cost": Decimal(1), "labor_cost": Decimal(1), "total_cost": Decimal(2),
            "unit_cost": Decimal(1), "snapshot_collected_at": SNAPSHOT}


def _issue(code, qty=10, unit="kg"):
    return {"line_id": f"{code}-1", "issue_date": date(2026, 11, 3), "work_order_code": code,
            "material_code": "M", "material_name": "料", "unit": unit, "quantity": Decimal(qty),
            "effective_unit_price": Decimal(1), "issue_cost": Decimal(1), "price_source": "x",
            "signed_cost_amount": Decimal(-1), "snapshot_collected_at": SNAPSHOT}


def _cost(orders, issues):
    return ExternalCost({"project_cost": SNAPSHOT, "production_issue": SNAPSHOT}, orders, issues)


def _mixed():
    # WO1 yields 8/10 = 80%; WO2 has no issues; WO3 mixes 盒 output with kg issues.
    return _cost([_order("WO1", "A"), _order("WO2", "A"), _order("WO3", "B", unit="盒")],
                 [_issue("WO1"), _issue("WO3")])


@pytest.fixture
def cost_env(blacklake_app, monkeypatch):
    app, _, _, _ = blacklake_app
    state = SimpleNamespace(read=AsyncMock(return_value=_mixed()), can_view=True,
                            access=AsyncMock(return_value=CostScope(FULL)))
    monkeypatch.setattr(external_production, "load_external_cost", state.read)
    monkeypatch.setattr(factory_production_gold, "load_external_cost", state.read)
    monkeypatch.setattr(factory_production_gold, "_can_view_cost", lambda _role: state.can_view)
    monkeypatch.setattr(factory_production_gold.process_secret, "resolve_cost_scope", state.access)
    app.include_router(factory_production_gold.router, prefix="/api/smartbi")
    return app, state


async def _ask_locale(app, locale, question="11 月出成率是多少？"):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(f"{PREFIX}/factory-analysis", headers={"Accept-Language": locale},
                                     json={**PERIOD, "question": question})
    assert response.status_code == 200, response.text
    return response.json()["data"]


@pytest.mark.asyncio
async def test_yield_answer_equals_the_cost_page_reading(cost_env):
    app, state = cost_env
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        page = (await client.get("/api/smartbi/factory/external-cost",
                                 params={"startDate": "2026-11-01", "endDate": "2026-11-30"})).json()["data"]
    data = await _ask_locale(app, "zh-CN")
    page_rate = float(page["summary"]["yieldRate"])
    assert page_rate == 80.0 and page["summary"]["yieldComparableOrders"] == 1
    assert f"{page_rate:.1f}%" in data["answer"]
    assert "按 1 张可比工单计算（共 3 张工单）" in data["answer"]
    # Both exits asked the same reader with the same period.
    page_call, ask_call = state.read.await_args_list[0], state.read.await_args_list[1]
    assert page_call.args == ask_call.args == (FACTORY, date(2026, 11, 1), date(2026, 11, 30))
    assert OLD_REFUSAL not in data["answer"] and data["status"] == "answered"
    # Period, why the other two were left out, and the snapshot time.
    assert data["answer"].startswith("11 月出成率为 80.0%")
    assert "没有领料记录 1 张" in data["answer"] and "无法换算成同一重量单位 1 张" in data["answer"]
    assert "采集于 2026-11-23 08:01 北京时间" in data["answer"]


@pytest.mark.asyncio
@pytest.mark.parametrize("denied", ("role", "scope"))
async def test_yield_without_cost_access_keeps_the_old_reply(cost_env, denied):
    app, state = cost_env
    if denied == "role":
        state.can_view = False
    else:
        state.access.return_value = SimpleNamespace(is_full=False, reason="partial")
    expected = {"role": "当前身份没有查看成本数据的权限，不能显示出成率。",
                "scope": "当前成本授权范围没有覆盖全部黑湖工单，不能显示出成率。"}[denied]
    data = await _ask_locale(app, "zh-CN")
    assert data["answer"] == expected  # Reason from the permission check, no numbers, no stale "no input data" line.
    assert not re.search(r"\d", data["answer"]) and "不含投入量" not in data["answer"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("locale", "word"), [("en-US", "does not have permission"), ("it-IT", "non ha il permesso")])
async def test_yield_denial_is_localized(cost_env, locale, word):
    app, state = cost_env
    state.can_view = False
    data = await _ask_locale(app, locale)
    assert word in data["answer"] and not _HAN.search(data["answer"]) and not re.search(r"\d", data["answer"])


@pytest.mark.asyncio
async def test_yield_read_failure_is_unavailable_not_answered(cost_env):
    app, state = cost_env
    state.read.side_effect = RuntimeError("fixture cost read failure")
    data = await _ask_locale(app, "zh-CN")
    assert data["status"] == "unavailable" and data["answer"] == "黑湖出成率数据读取失败，请重试。"


@pytest.mark.asyncio
async def test_yield_without_a_cost_source_keeps_the_old_reply(cost_env):
    app, state = cost_env
    state.read.return_value = None
    data = await _ask_locale(app, "zh-CN")
    assert data["answer"] == OLD_REFUSAL


@pytest.mark.asyncio
async def test_yield_with_zero_comparable_orders_explains_why(cost_env):
    app, state = cost_env
    state.read.return_value = _cost([_order("WO1", "A"), _order("WO2", "A")], [])
    data = await _ask_locale(app, "zh-CN")
    assert "有 2 张工单，但没有一张能算出出成率" in data["answer"]
    assert "没有领料记录 2 张" in data["answer"] and "%" not in data["answer"].split("原因")[0]
    assert OLD_REFUSAL not in data["answer"]


@pytest.mark.asyncio
async def test_yield_without_any_work_order_says_so(cost_env):
    app, state = cost_env
    state.read.return_value = _cost([], [])
    data = await _ask_locale(app, "zh-CN")
    assert "没有工单，无法计算出成率" in data["answer"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("locale", "expected"), [
    ("en-US", "production yield was 80.0%, from 1 comparable work orders out of 3"),
    ("it-IT", "la resa di produzione è 80,0%, calcolata su 1 ordini confrontabili su 3"),
])
async def test_yield_is_localized(cost_env, locale, expected):
    app, _ = cost_env
    data = await _ask_locale(app, locale)
    assert expected in data["answer"] and not _HAN.search(data["answer"]), data["answer"]


def test_product_scope_uses_that_products_row_and_reasons():
    from smartbi.services.external_production import external_cost_payload

    payload = external_cost_payload(_mixed())
    a = blacklake_yield.answer(payload, "11 月", "A", "zh-CN", with_source=False)
    assert "产品A（A）出成率为 80.0%" in a
    assert "按 1 张可比工单计算（共 2 张工单）" in a and "80.0%" in a
    b = blacklake_yield.answer(payload, "11 月", "B", "zh-CN", with_source=False)
    assert "没有一张能算出出成率" in b and "无法换算成同一重量单位 1 张" in b
    c = blacklake_yield.answer(payload, "11 月", "ZZ", "zh-CN", with_source=False)
    assert "没有工单，无法计算出成率" in c


@pytest.mark.asyncio
async def test_configured_route_answers_yield_and_respects_access(blacklake_app, monkeypatch):
    app, rows, read, _ = blacklake_app
    state = SimpleNamespace(read=AsyncMock(return_value=_mixed()), can_view=True)
    monkeypatch.setattr(external_production, "business_today", lambda: date(2026, 11, 24))
    monkeypatch.setattr(external_production, "has_configured_blacklake", AsyncMock(return_value=True))

    async def read_configured(factory_id, start, end, *, configured_source):
        return await read(factory_id, start, end)

    monkeypatch.setattr(external_production, "load_external_production", read_configured)
    monkeypatch.setattr(external_production, "load_external_cost", state.read)
    monkeypatch.setattr(factory_production_gold, "_can_view_cost", lambda _role: state.can_view)
    monkeypatch.setattr(factory_production_gold.process_secret, "resolve_cost_scope",
                        AsyncMock(return_value=CostScope(FULL)))
    monkeypatch.setattr("common.llm_router.call_chain", AsyncMock(return_value=None))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        ok = (await client.post(f"{PREFIX}/factory-analysis", json={
            "question": "11 月出成率是多少", "periodType": "all", "year": 2026})).json()["data"]
        state.can_view = False
        denied = (await client.post(f"{PREFIX}/factory-analysis", json={
            "question": "11 月出成率是多少", "periodType": "all", "year": 2026})).json()["data"]
    assert "出成率为 80.0%" in ok["answer"] and "采集于 2026-11-23 08:01 北京时间" in ok["answer"]
    assert state.read.await_args_list[0].kwargs == {"configured_source": True}
    assert denied["answer"].startswith("当前身份没有查看成本数据的权限，不能显示出成率。")
    assert "80.0" not in denied["answer"] and "不含投入量" not in denied["answer"]
