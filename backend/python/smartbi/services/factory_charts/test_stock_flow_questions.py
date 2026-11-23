"""Factory HTTP contracts for verified movements and product balances."""
import json
from datetime import datetime, timezone

import pandas as pd
import pytest
from httpx import ASGITransport, AsyncClient

from . import blacklake_production, native_period, sources, stock_flow
from .engine import Dataset
from .test_detail_api import app_for, clean_details  # noqa: F401
from .test_native_relative_period import analysis_cache, ask, harness  # noqa: F401

pytestmark = pytest.mark.asyncio


def _blacklake_report():
    return Dataset(pd.DataFrame([{
        "日期": "2026-11-23", "产品ID": "blacklake:other", "产品": "外部样本", "产品编码": "other",
        "工序": "成品入库", "单位": "kg", "良品数": 789, "不良数": 0,
    }]), f"{blacklake_production.SOURCE_KEY} · synthetic production report")


@pytest.mark.parametrize("locale,question,notice,prompt", [
    ("zh-CN", "出库多少库存", "当前没有可核验的库存流水。", "现在库存多少"),
    ("en-US", "How much inventory was received?", "There are no verifiable stock movement records",
     "How much stock is available now?"),
    ("it-IT", "Quante giacenze sono state spedite?", "Non sono disponibili movimenti di magazzino verificabili",
     "Quante giacenze ci sono ora?"),
    ("zh-CN", "库存退料多少", "当前没有可核验的库存流水。", "现在库存多少"),
    ("en-US", "How much inventory was returned?", "There are no verifiable stock movement records",
     "How much stock is available now?"),
    ("it-IT", "Quante giacenze sono state trasferite?", "Non sono disponibili movimenti di magazzino verificabili",
     "Quante giacenze ci sono ora?"),
    ("zh-CN", "库存已经出库了多少", "当前没有可核验的库存流水。", "现在库存多少"),
    ("en-US", "How much inventory did we receive?", "There are no verifiable stock movement records",
     "How much stock is available now?"),
    ("it-IT", "Quante giacenze abbiamo spedito?", "Non sono disponibili movimenti di magazzino verificabili",
     "Quante giacenze ci sono ora?"),
])
@pytest.mark.parametrize("provider_available", [True, False])
@pytest.mark.parametrize("with_blacklake_report", [False, True])
async def test_missing_flow_does_not_enter_snapshot_planner_or_rule_fallback(
    locale, question, notice, prompt, provider_available, with_blacklake_report, monkeypatch, harness, analysis_cache,
):
    if with_blacklake_report:
        load = sources.load

        async def with_report(*args, **kwargs):
            datasets, errors, gaps = await load(*args, **kwargs)
            return [*datasets, _blacklake_report()], errors, gaps

        monkeypatch.setattr(sources, "load", with_report)

    async def provider(_slot, payload, **kwargs):
        if not provider_available:
            raise RuntimeError("planner unavailable")
        body = json.loads(payload["messages"][1]["content"])
        choice = next(item for item in body["catalog"] if item["sourceKey"] == "finished-goods-inventory")
        return {"choices": [{"message": {"content": json.dumps({"selected_ids": [choice["id"]]})}}]}

    monkeypatch.setattr("common.llm_router.call_chain", provider)
    result = await ask(question, locale=locale)
    assert result["status"] == "unavailable" and notice in result["answer"]
    assert result["followUpQuestions"] == [prompt]
    assert result["facts"] == result["catalog"] == result["recommendations"] == []
    assert harness["loads"] > 0 and harness["plan_versions"] == []
    assert result["plannerMode"]["mode"] == "rule"
    clicked = await ask(prompt, locale=locale, contextId=result["contextId"])
    assert clicked["status"] == "answered"
    assert any(fact["value"] == "123" and fact["unit"] == "袋" for fact in clicked["facts"])


@pytest.mark.parametrize("locale,question,source,day,quantity,unit,expected", [
    ("en-US", "How much inventory was received?", "purchase", "日期", "入库数量", "单位", "Confirmed purchase receipts"),
    ("it-IT", "Quante giacenze sono state spedite?", "finished-goods-shipment", "发货日期", "数量", "数量单位",
     "Quantità verificate spedite di prodotti finiti"),
    ("zh-CN", "领用多少", "wip-flow", "日期", "流量", "单位", "可核验的半成品领用量"),
    ("zh-CN", "库存已经出库了多少", "finished-goods-shipment", "发货日期", "数量", "数量单位", "可核验的成品发货量"),
    ("en-US", "How much inventory did we receive?", "purchase", "日期", "入库数量", "单位", "Confirmed purchase receipts"),
    ("it-IT", "Quante giacenze abbiamo spedito?", "finished-goods-shipment", "发货日期", "数量", "数量单位",
     "Quantità verificate spedite di prodotti finiti"),
])
async def test_flow_counts_only_verified_movement_rows(
    locale, question, source, day, quantity, unit, expected, monkeypatch, harness,
):
    load = sources.load

    async def with_flow(*args, **kwargs):
        datasets, errors, gaps = await load(*args, **kwargs)
        datasets = [dataset for dataset in datasets if dataset.source.split(" · ", 1)[0] != source]
        rows = [
            {day: "2026-04-01", quantity: 8, unit: "袋"},
            {day: "2026-05-06", quantity: 12, unit: "袋"},
            {day: "2026-05-06", quantity: 7, unit: "kg"},
            {day: "bad date", quantity: 88888, unit: "袋"},
        ]
        datasets.append(Dataset(pd.DataFrame(rows), source + " · synthetic verified rows"))
        if source == "finished-goods-shipment":
            datasets.append(_blacklake_report())
        return datasets, errors, gaps

    monkeypatch.setattr(sources, "load", with_flow)
    result = await ask(question, locale=locale)
    assert result["status"] == "answered"
    assert expected in result["answer"] and "2026-04-01" in result["answer"] and "2026-05-06" in result["answer"]
    assert {(fact["value"], fact["unit"]) for fact in result["facts"]} == {("20", "袋"), ("7", "kg")}
    assert result["catalog"] == result["recommendations"] == result["followUpQuestions"] == []
    assert harness["plan_versions"] == []


async def test_flow_with_unknown_subject_cannot_use_factory_totals(monkeypatch):
    load = sources.load

    async def with_receipts(*args, **kwargs):
        datasets, errors, gaps = await load(*args, **kwargs)
        receipts = pd.DataFrame([{"日期": "2026-04-01", "入库数量": 42, "单位": "袋"}])
        return [*datasets, Dataset(receipts, "purchase · synthetic verified rows")], errors, gaps

    monkeypatch.setattr(sources, "load", with_receipts)
    unknown = await ask("收货多少", analysisSubject="product-absent")
    assert unknown["status"] == "clarification" and unknown["facts"] == []
    assert (await ask("收货多少"))["facts"][0]["value"] == "42"


async def test_missing_flow_without_a_balance_has_no_suggestion(monkeypatch):
    load = sources.load

    async def without_stock(*args, **kwargs):
        datasets, errors, gaps = await load(*args, **kwargs)
        return [dataset for dataset in datasets if dataset.source.split(" · ", 1)[0]
                not in native_period.CURRENT_STOCK_SOURCES], errors, gaps

    monkeypatch.setattr(sources, "load", without_stock)
    result = await ask("How much inventory was received?", locale="en-US")
    assert result["status"] == "unavailable" and result["followUpQuestions"] == []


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


async def test_named_current_balance_matches_today_and_scoped_recommendations(monkeypatch, analysis_cache):
    instant = datetime(2026, 11, 23, 2, 0, tzinfo=timezone.utc)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return instant.astimezone(tz)

    monkeypatch.setattr(native_period, "datetime", Clock)
    today = await ask("今天演示产品A库存多少", role="viewer")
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


@pytest.mark.parametrize("locale,question,kind", [
    ("zh-CN", "今天库存多少", "balance"),
    ("zh-CN", "现在成品库存多少", "balance"),
    ("en-US", "How much inventory do we have today?", "balance"),
    ("en-US", "How much stock is available now?", "balance"),
    ("it-IT", "Quante giacenze ci sono oggi?", "balance"),
    ("zh-CN", "今天产量多少", "production"),
    ("zh-CN", "各产品产量多少", "production"),
    ("en-US", "What is the total production output?", "production"),
    ("en-US", "Show production output by product", "production"),
    ("it-IT", "Qual è la quantità totale prodotta?", "production"),
    ("zh-CN", "采购入库多少钱", "purchase"),
    ("zh-CN", "采购入库支付了多少", "purchase"),
    ("en-US", "What was the value of inventory we received from suppliers?", "purchase"),
    ("en-US", "How much did we spend on stock received?", "purchase"),
    ("it-IT", "Qual è l'importo delle scorte ricevute da fornitori?", "purchase"),
    ("zh-CN", "销售发货多少钱", "sales"),
    ("zh-CN", "销售发货收入是多少", "sales"),
    ("en-US", "What was the sales value of goods we shipped?", "sales"),
    ("en-US", "Show the revenue from inventory dispatched for sales", "sales"),
    ("it-IT", "Quanto costa la merce spedita ai clienti?", "sales"),
])
async def test_balance_production_and_monetary_asks_keep_their_original_routes(
    locale, question, kind, harness, monkeypatch, analysis_cache,
):
    load = sources.load

    async def with_money(*args, **kwargs):
        datasets, errors, gaps = await load(*args, **kwargs)
        purchases = pd.DataFrame([
            {"日期": day, "原料": "盐", "供应商": supplier, "单位": "kg", "入库数量": 5, "入库金额": amount}
            for day, supplier, amount in [("2026-11-22", "甲", 400), ("2026-11-23", "乙", 500)]
        ])
        sales = pd.DataFrame([
            {"日期": day, "客户": buyer, "销售金额": amount}
            for day, buyer, amount in [("2026-11-22", "甲", 1500), ("2026-11-23", "乙", 1700)]
        ])
        return [*datasets, Dataset(purchases, "purchase · confirmed receipts", currency="CNY"),
                Dataset(sales, "sales · confirmed orders", currency="CNY")], errors, gaps

    async def provider(_slot, payload, **kwargs):
        body = json.loads(payload["messages"][1]["content"])
        if isinstance(body, list):
            result = {"rankings": [{"id": row["id"], "reason_code": row["allowed_reason_codes"][0]} for row in body]}
        else:
            candidate = next(row for row in body["catalog"] if row["sourceKey"] == kind
                             and (kind != "purchase" or row["familyId"] == "purchase.suppliers"))
            result = {"selected_ids": [candidate["id"]]}
        return {"choices": [{"message": {"content": json.dumps(result)}}]}

    monkeypatch.setattr(sources, "load", with_money)
    monkeypatch.setattr("common.llm_router.call_chain", provider)
    result = await ask(question, locale=locale)
    assert result["status"] == "answered" and result["facts"]
    if kind == "balance":
        assert any(fact["value"] == "123" and fact["unit"] == "袋" for fact in result["facts"])
        assert not harness["plan_versions"]
    else:
        assert harness["plan_versions"]
        assert result["recommendations"] and all(
            row["source"].startswith(kind + " · ") for row in result["recommendations"])
        if kind in {"purchase", "sales"}:
            assert any(fact["value"] == {"purchase": "900", "sales": "3,200"}[kind] for fact in result["facts"])


@pytest.mark.parametrize("question", [
    "物料入库单价多少",
    "发货后还剩多少库存",
    "How much inventory is available after we shipped?",
    "Quante giacenze sono rimaste dopo le spedizioni?",
    "How much inventory did we receive on November 15?",
    "Quante giacenze abbiamo spedito il 15 novembre?",
    "11月15日库存已经出库了多少",
])
async def test_movement_words_do_not_override_the_metric_or_a_date(question):
    assert stock_flow.recognize(question) is None
