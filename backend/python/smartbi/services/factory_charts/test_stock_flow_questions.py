"""Factory HTTP contracts for verified movements and product balances."""
import json
from datetime import datetime, timezone

import pandas as pd
import pytest
from httpx import ASGITransport, AsyncClient

from . import native_period, sources
from .engine import Dataset
from .test_detail_api import app_for, clean_details  # noqa: F401
from .test_native_relative_period import analysis_cache, ask, harness  # noqa: F401

pytestmark = pytest.mark.asyncio


def select_source(monkeypatch, source, family=None):
    original_provider = __import__("common.llm_router", fromlist=["call_chain"]).call_chain

    async def provider(slot, payload, **kwargs):
        body = json.loads(payload["messages"][1]["content"])
        if isinstance(body, dict):
            selected = next(item for item in body["catalog"] if item["sourceKey"] == source
                            and (family is None or item["familyId"] == family))
            return {"choices": [{"message": {"content": json.dumps({"selected_ids": [selected["id"]]})}}]}
        return await original_provider(slot, payload, **kwargs)

    monkeypatch.setattr("common.llm_router.call_chain", provider)


_FLOW_QUESTIONS = [
    ("en-US", "How much inventory was received?"),
    ("it-IT", "Quante giacenze sono state spedite?"),
    ("zh-CN", "出库多少库存"),
    ("zh-CN", "库存已经出库了多少"),
    ("en-US", "How much inventory did we receive?"),
    ("it-IT", "Quante giacenze abbiamo spedito?"),
    ("zh-CN", "仓库已发出了多少成品？"),
    ("zh-CN", "有多少物料已经入库？"),
    ("en-US", "How many goods have we dispatched?"),
    ("en-US", "How much stock has the warehouse received?"),
    ("it-IT", "Quanta merce è stata spedita dal magazzino?"),
]
_NO_MOVEMENT = {
    "zh-CN": ("这类收发货数量目前答不了", "现在库存多少"),
    "en-US": ("I can’t verify the stock movement quantity", "How much stock is available now?"),
    "it-IT": ("Non posso verificare la quantità movimentata", "Quante giacenze ci sono ora?"),
}


def assert_blocked(result, locale, mode="ai"):
    notice, prompt = _NO_MOVEMENT[locale]
    assert result["status"] == "unavailable" and notice in result["answer"]
    assert result["plannerMode"]["mode"] == mode
    assert result["facts"] == result["selectedIds"] == result["catalog"] == result["recommendations"] == []
    assert result["followUpQuestions"] == [prompt]


@pytest.mark.parametrize("locale,question", _FLOW_QUESTIONS)
async def test_guard_blocks_balance_chosen_by_the_planner(locale, question, monkeypatch, harness, analysis_cache):
    select_source(monkeypatch, "finished-goods-inventory")
    result = await ask(question, locale=locale)
    assert_blocked(result, locale)
    assert len(harness["plan_versions"]) == 1
    clicked = await ask(result["followUpQuestions"][0], locale=locale, contextId=result["contextId"])
    assert clicked["status"] == "answered"
    assert any(fact["value"] == "123" and fact["unit"] == "袋" for fact in clicked["facts"])


async def test_guard_blocks_balance_chosen_by_rule_fallback(monkeypatch, harness, analysis_cache):
    async def unavailable(*args, **kwargs):
        raise RuntimeError("planner unavailable")

    monkeypatch.setattr("common.llm_router.call_chain", unavailable)
    result = await ask("How much inventory did we receive?", locale="en-US")
    assert_blocked(result, "en-US", mode="rule")
    assert len(harness["plan_versions"]) == 1


def add_review_sources(monkeypatch):
    load = sources.load

    async def with_review_sources(*args, **kwargs):
        datasets, errors, gaps = await load(*args, **kwargs)
        purchases = pd.DataFrame([
            {"日期": day, "原料": "盐", "供应商": supplier, "单位": "kg", "入库数量": qty, "入库金额": amount}
            for day, supplier, qty, amount in [("2026-11-22", "甲", 11, 400), ("2026-11-23", "乙", 17, 500)]
        ])
        sales = pd.DataFrame([
            {"日期": "2026-11-22", "客户": "甲", "销售金额": 1500},
            {"日期": "2026-11-23", "客户": "乙", "销售金额": 1700},
        ])
        shipments = pd.DataFrame([
            {"发货日期": "2026-11-22", "数量": 31, "数量单位": "袋"},
            {"发货日期": "2026-11-23", "数量": 7, "数量单位": "袋"},
        ])
        for dataset in datasets:
            if dataset.source.startswith("inventory · "):
                dataset.frame["库龄天数"] = [8, 62]
        return [*datasets, Dataset(purchases, "purchase · confirmed receipts", currency="CNY"),
                Dataset(sales, "sales · confirmed orders", currency="CNY"),
                Dataset(shipments, "finished-goods-shipment · synthetic verified rows")], errors, gaps

    monkeypatch.setattr(sources, "load", with_review_sources)


@pytest.mark.parametrize("locale,question,source,family,expected", [
    ("zh-CN", "采购入库款合计是多少？", "purchase", "purchase.suppliers", ("900", "元")),
    ("it-IT", "Quanto vale la merce che abbiamo ricevuto?", "purchase", "purchase.suppliers", ("900", "元")),
    ("en-US", "What did we earn from the goods we shipped?", "sales", None, ("3,200", "元")),
    ("it-IT", "Quanto vale la merce che abbiamo spedito?", "sales", None, ("3,200", "元")),
    ("zh-CN", "库存库龄按收货批次分组", "inventory", "inventory.stock.materials", ("17,000", "kg")),
    ("en-US", "Show inventory aging by receipt batch", "inventory", "inventory.stock.materials", ("17,000", "kg")),
    ("en-US", "Which inventory issues need attention?", "inventory", "inventory.stock.materials", ("17,000", "kg")),
])
async def test_review_normal_questions_keep_main_selection(
    locale, question, source, family, expected, monkeypatch, harness, analysis_cache,
):
    add_review_sources(monkeypatch)
    select_source(monkeypatch, source, family)
    result = await ask(question, locale=locale)
    assert result["status"] == "answered" and result["plannerMode"]["mode"] == "ai"
    assert [(fact["value"], fact["unit"]) for fact in result["facts"]] == [expected]
    assert len(harness["plan_versions"]) == 1
    assert [item["source"].split(" · ", 1)[0] for item in result["recommendations"]] == [source]


@pytest.mark.parametrize("locale,question", [
    ("zh-CN", "原料已经出库了多少？"),
    ("en-US", "How much raw material inventory did we ship?"),
    ("en-US", "How much finished goods inventory did we receive?"),
    ("en-US", "How much stock did we receive two weeks ago?"),
    ("it-IT", "Quanta merce abbiamo spedito due settimane fa?"),
])
async def test_review_scope_questions_do_not_substitute_balance_or_other_events(
    locale, question, monkeypatch, harness, analysis_cache,
):
    add_review_sources(monkeypatch)
    select_source(monkeypatch, "inventory", "inventory.stock.materials")
    result = await ask(question, locale=locale)
    assert_blocked(result, locale)
    assert len(harness["plan_versions"]) == 1


async def test_non_balance_inventory_chart_survives_movement_word(monkeypatch, harness, analysis_cache):
    add_review_sources(monkeypatch)
    select_source(monkeypatch, "inventory", "inventory.stock.age")
    result = await ask("Show inventory aging for goods we received", locale="en-US")
    assert result["status"] == "answered" and result["recommendations"]
    assert result["recommendations"][0]["id"] == "inventory.stock.age:bar"
    assert len(harness["plan_versions"]) == 1


@pytest.mark.parametrize("locale,question,prompts", [
    ("zh-CN", "今天产量多少", ["再看质量指标", "换一个分析维度", "查看更多图表"]),
    ("en-US", "How much inventory was received today?",
     ["Show quality metrics", "Analyze a different dimension", "Show more charts"]),
    ("it-IT", "Quante giacenze sono state spedite oggi?",
     ["Mostra gli indicatori di qualità", "Analizza un'altra dimensione", "Mostra altri grafici"]),
])
async def test_follow_up_prompts_use_request_language(locale, question, prompts, analysis_cache):
    first = await ask(question, locale=locale)
    second = await ask(question, locale=locale, contextId=first["contextId"])
    assert first["status"] == second["status"] == "answered"
    assert first["followUpQuestions"] == second["followUpQuestions"] == prompts


@pytest.mark.parametrize("question", ["今天演示产品A库存", "今天演示产品A库存多少"])
async def test_named_current_balance_matches_today_and_scoped_recommendations(question, monkeypatch, analysis_cache):
    instant = datetime(2026, 11, 23, 2, 0, tzinfo=timezone.utc)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return instant.astimezone(tz)

    monkeypatch.setattr(native_period, "datetime", Clock)
    today = await ask(question, role="viewer")
    now = await ask("现在演示产品A库存多少", role="viewer", contextId=today["contextId"])
    assert today["status"] == now["status"] == "answered"
    assert today["analysisSubject"] and today["analysisSubject"] == now["analysisSubject"]
    assert today["facts"] == now["facts"]
    assert today["answer"] == now["answer"] and "读取于 2026-11-23 10:00" in today["answer"]
    assert "演示产品A" in today["answer"]
    expected = {("123", "袋"), ("456", "盒"), ("52", "kg")}
    assert {(fact["value"], fact["unit"]) for fact in today["facts"]} == expected
    async with AsyncClient(transport=ASGITransport(app=app_for(role="viewer")), base_url="http://test") as client:
        response = await client.post("/factory-recommendations", json={
            "source": "business", "include_current_stock": True, "guided": True,
            "analysis_subject": today["analysisSubject"], "use_ai": False,
        })
    assert response.status_code == 200
    readings = response.json()["data"]["currentStock"]
    assert readings["readAt"] == "2026-11-23 10:00"
    assert {(row["value"], row["unit"]) for row in readings["balances"]} == expected


async def test_named_product_without_stock_has_no_balance_or_zero():
    name = "演示产品B"
    first = await ask("今天演示产品A库存多少")
    for result in (await ask(f"今天{name}库存多少"),
                   await ask(f"现在{name}库存多少", contextId=first["contextId"])):
        assert result["status"] == "unavailable" and result["facts"] == []
        assert f"没有「{name}」的当前库存记录。" in result["answer"]
        assert "0袋" not in result["answer"] and "123袋" not in result["answer"]


@pytest.mark.parametrize("question", ["今天产量和成品库存多少", "今天采购和库存多少", "今天未建档饼干库存多少"])
async def test_catalogue_does_not_turn_mixed_or_unknown_questions_into_balance_lookups(question, harness):
    ordinary = await ask("今天产量多少")
    first = await ask(question)
    second = await ask(question, contextId=ordinary["contextId"])
    for result in (first, second):
        assert result["status"] == "answered" and result["analysisSubject"] is None
        assert result["period"] == ordinary["period"]
        assert result["facts"] == ordinary["facts"]
        assert "1,000袋" in result["answer"] and "的当前库存记录" not in result["answer"]
    assert len(harness["plan_versions"]) == 3


async def test_material_balance_uses_only_the_authorized_named_material(harness):
    today = await ask("今天盐库存多少")
    now = await ask("现在盐库存多少", contextId=today["contextId"])
    assert today["status"] == now["status"] == "answered"
    assert today["analysisSubject"] == now["analysisSubject"] and today["analysisSubject"]
    assert today["facts"] == now["facts"]
    assert [(fact["value"], fact["unit"]) for fact in today["facts"]] == [("9,000", "kg")]
    assert harness["plan_versions"] == []


@pytest.mark.parametrize("name", ["和牛肉丸", "与众不同饼干"])
async def test_catalogued_product_name_can_contain_a_character_used_as_a_conjunction(name, monkeypatch, harness):
    load = sources.load

    async def rename(*args, **kwargs):
        datasets, errors, gaps = await load(*args, **kwargs)
        for dataset in datasets:
            if "产品" in dataset.frame:
                dataset.frame["产品"] = dataset.frame["产品"].replace("演示产品A", name)
        return datasets, errors, gaps

    monkeypatch.setattr(sources, "load", rename)
    result = await ask(f"今天{name}库存多少")
    assert result["status"] == "answered" and name in result["answer"]
    assert any(fact["value"] == "123" and fact["unit"] == "袋" for fact in result["facts"])
    assert harness["plan_versions"] == []
