"""Actual page and Java-facing routes over the same Blacklake snapshot."""
import ast
import json
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from common import llm_router
from smartbi.api import financial_dashboard
from smartbi.services import external_production
from . import blacklake_decision, blacklake_yield, conversation_store
from .test_blacklake_metric_contract import COLLECTED, FACTORY, WEEK, _post, metric_app  # noqa: F401


@pytest.fixture
def page_app(metric_app, monkeypatch):
    monkeypatch.setattr(external_production, "business_today", lambda: date(2026, 11, 26))
    monkeypatch.setattr(conversation_store, "_STORE", conversation_store.MemoryConversationStore())
    monkeypatch.setattr(blacklake_yield, "read", AsyncMock(return_value={
        "summary": {"workOrderCount": 58, "yieldComparableOrders": 22, "yieldRate": Decimal("98.70336")},
        "workOrders": [], "products": [], "stale": False,
        "costCollectedAt": COLLECTED, "issueCollectedAt": COLLECTED,
    }))
    app = FastAPI()

    @app.middleware("http")
    async def identity(request, call_next):
        request.state.factory_id = FACTORY
        request.state.user_id = 1309
        request.state.role = "factory_super_admin"
        return await call_next(request)

    app.include_router(financial_dashboard.router)
    return app


async def ask(app, question, **params):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/factory-analysis", json={"question": question, **params})
    assert response.status_code == 200, response.text
    return response.json()["data"]


@pytest.mark.asyncio
@pytest.mark.parametrize("question,metric,scope,dates,reading", [
    ("上周不良有哪些", "defects", None, WEEK, "砍排修油 523.00 KG"),
    ("上周产量多少", "good", None, WEEK, "9473.73 KG"),
    ("上周各工序不良数量是多少", "defects", "process", WEEK, "砍排修油 523.00 KG"),
    ("本月出成率", "yield", None, {"startDate": "2026-11-01", "endDate": "2026-11-30"}, "98.7%"),
])
async def test_page_and_java_facing_contract_return_the_same_reading(
    page_app, metric_app, monkeypatch, question, metric, scope, dates, reading,
):
    async def choice(messages, choices, **kwargs):
        assert kwargs["name"] == "metric"
        context = json.loads(messages[-1]["content"])
        assert context["question"] == question and context["businessDate"] == "2026-11-26"
        selected = [code for code, _ in blacklake_decision._METRIC_CHOICES].index(metric)
        return {value: 0.9 if index == selected else 0.0 for index, (value, _) in enumerate(choices)}

    async def parameters(slot, payload, *, content_validator, **kwargs):
        assert slot is llm_router.SLOT.DECISION
        assert json.loads(payload["messages"][-1]["content"])["question"] == question
        raw = json.dumps({"metric": metric, "scope": scope, "start": dates["startDate"], "end": dates["endDate"], "needs_period": False})
        assert content_validator(raw) is None
        assert content_validator(json.dumps({"metric": "orders"})) == "invalid_blacklake_plan"
        return {"choices": [{"message": {"content": raw}}]}

    pick = AsyncMock(side_effect=choice)
    extract = AsyncMock(side_effect=parameters)
    monkeypatch.setattr(llm_router, "call_decision_choice", pick)
    monkeypatch.setattr(llm_router, "call_chain", extract)
    if metric == "yield":
        external_production.load_external_production.side_effect = RuntimeError("report snapshot unavailable")
    page = await ask(page_app, question)
    internal, _ = metric_app
    java = await _post(internal, {"metric": metric, **dates, "scope": scope})
    assert java.status_code == 200, java.text
    assert page["status"] == "answered" and page["plannerMode"]["mode"] == "ai"
    assert page["period"]["startDate"] == dates["startDate"] and page["period"]["endDate"] == dates["endDate"]
    assert page["answer"] == java.json()["data"]["answer"]
    assert reading in page["answer"] and "999" not in page["answer"]
    assert pick.await_count == extract.await_count == 1


@pytest.mark.asyncio
async def test_page_does_not_read_business_data_when_both_decision_providers_fail(page_app, monkeypatch):
    exhausted = llm_router.LLMChainExhausted("decision", ["test: unavailable"])
    for name in ("call_decision_choice", "call_aliyun_decision_choice"):
        monkeypatch.setattr(llm_router, name, AsyncMock(side_effect=exhausted))
    monkeypatch.setattr(blacklake_decision.DecisionMatcher, "choose_qwen", AsyncMock(side_effect=exhausted))
    result = await ask(page_app, "上周各工序不良数量是多少")
    assert result["status"] == "unavailable" and "暂时无法回答" in result["answer"]
    assert not result["facts"] and not result["recommendations"]
    external_production.load_external_production.assert_not_awaited()
    blacklake_yield.read.assert_not_awaited()


@pytest.mark.asyncio
async def test_configured_decision_chain_is_available_after_native_failures(page_app, monkeypatch):
    exhausted = llm_router.LLMChainExhausted("decision", ["native not configured"])
    for name in ("call_decision_choice", "call_aliyun_decision_choice"):
        monkeypatch.setattr(llm_router, name, AsyncMock(side_effect=exhausted))
    fallback = AsyncMock(return_value={"A": 0.81, "B": 0.04})
    monkeypatch.setattr(blacklake_decision.DecisionMatcher, "choose_qwen", fallback)
    params = {"metric": "good", "start": "2026-11-16", "end": "2026-11-22", "needs_period": False}
    raw = json.dumps(params)
    monkeypatch.setattr(llm_router, "call_chain", AsyncMock(return_value={
        "choices": [{"message": {"content": raw}}]}))
    result = await ask(page_app, "上周产量多少")
    assert result["status"] == "answered" and "9473.73 KG" in result["answer"]
    fallback.assert_awaited_once()


@pytest.mark.asyncio
async def test_page_holds_missing_date_binding_and_resolves_the_explicit_picker(page_app, monkeypatch):
    model = AsyncMock(return_value=blacklake_decision.Plan(metric="good"))
    monkeypatch.setattr(blacklake_decision, "decide", model)
    first = await ask(page_app, "上周产量多少")
    assert first["status"] == "clarification"
    assert not first["facts"] and first["period"]["startDate"] is None
    external_production.load_external_production.assert_not_awaited()
    selected = {"year": 2026, "periodType": "month_range", "startMonth": 11, "endMonth": 11}
    for question in ("上周产量多少", "Show production year to date.", "Show production for Q3."):
        unresolved = await ask(page_app, question, **selected)
        assert unresolved["status"] == "clarification", unresolved
        external_production.load_external_production.assert_not_awaited()

    resumed = await ask(page_app, "用所选期间", contextId=first["contextId"], **selected)
    assert resumed["status"] == "answered", resumed
    assert resumed["period"]["startDate"] == "2026-11-01" and resumed["period"]["endDate"] == "2026-11-30"
    assert model.await_args.kwargs["selected_period"] == (date(2026, 11, 1), date(2026, 11, 30))
    external_production.load_external_production.assert_awaited_once_with(
        FACTORY, date(2026, 11, 1), date(2026, 11, 30), configured_source=True)


def test_blacklake_ask_has_no_sentence_recognizer_or_regex_metric_dispatch():
    root = Path(__file__).resolve().parents[3]
    paths = {
        "smartbi/api/financial_dashboard.py": {"factory_analysis", "_factory_analysis_turn", "_render_factory_analysis_turn"},
        "smartbi/services/factory_charts/blacklake_ask.py": {"render"},
        "smartbi/services/factory_charts/configured_blacklake_ask.py": {"answer", "_report_answer", "_cost_answer"},
        "smartbi/services/factory_charts/blacklake_decision.py": {"decide", "_choose_metric", "_parameters"},
        "smartbi/services/factory_charts/blacklake_metric.py": {"answer", "report_intent", "answer_production"},
    }
    date_sku_and_locale_helpers = {
        "_period", "_foreign_production_period", "_question_locale", "explicit_code",
        "has_day_range", "has_written_date",
    }
    for path, selected in paths.items():
        tree = ast.parse((root / path).read_text(encoding="utf-8"))
        functions = [node for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))]
        assert "recognize" not in {node.name for node in functions}, path
        assert not any(isinstance(node, ast.Attribute) and node.attr == "recognize"
                       for node in ast.walk(tree)), path
        assert selected <= {node.name for node in functions}, path
        for function in functions:
            if (path.endswith("/financial_dashboard.py") and function.name not in selected
                    or function.name in date_sku_and_locale_helpers):
                continue
            assert not any(isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                           and node.func.attr in {"search", "match", "fullmatch", "findall", "finditer"}
                           for node in ast.walk(function)), (path, function.name)
