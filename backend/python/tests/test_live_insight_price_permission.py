"""Price projection through signed chart and general-analysis routes with Redis."""
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from auth_middleware import JWTAuthMiddleware
from common import llm_router
from smartbi.api import chart_insight, chat
from smartbi.services import insight_price_visibility
from smartbi.services.insights import chart_insight_service
from tests.analysis_cache_fixtures import analysis_cache  # noqa: F401
from tests.test_chart_insight_answer_cache import FACTORY, PATH, SECRET, headers, payload


@pytest.fixture
async def entry(monkeypatch, analysis_cache):
    policy = SimpleNamespace(allowed=False, available=True, calls=[])
    monkeypatch.setenv("JAVA_API_BASE_URL", "http://127.0.0.1:10010")
    monkeypatch.setenv("INTERNAL_API_SECRET", "synthetic-insight-test-internal-key")

    def check(request):
        assert request.url.path == "/api/internal/permissions/insight-price-view"
        assert request.headers["X-Internal-Key"] == "synthetic-insight-test-internal-key"
        params = dict(request.url.params)
        assert params == {"factoryId": FACTORY, "userId": "42", "role": "viewer"}
        policy.calls.append(params)
        return httpx.Response(200 if policy.available else 503,
                              json={"success": True, "data": {"allowed": policy.allowed}})

    transport = httpx.MockTransport(check)
    monkeypatch.setattr(insight_price_visibility.httpx, "AsyncClient",
                        lambda **kwargs: AsyncClient(transport=transport, **kwargs))
    monkeypatch.delenv("CHART_INSIGHT_DETERMINISTIC_FIRST", raising=False)
    budget = SimpleNamespace(check_budget=AsyncMock(return_value=SimpleNamespace(blocked=False)),
                             consume=AsyncMock())
    monkeypatch.setattr(chart_insight, "_service",
                        chart_insight_service.ChartInsightService(pool=None, budget_tracker=budget))
    app = FastAPI()
    app.add_middleware(JWTAuthMiddleware, jwt_secret=SECRET)
    app.include_router(chart_insight.router, prefix="/api/smartbi")
    app.include_router(chat.router, prefix="/api/chat")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client, policy


def _events(response):
    assert response.status_code == 200
    return [(lines[0].removeprefix("event: "), json.loads(lines[1].removeprefix("data: ")))
            for frame in response.text.strip().split("\n\n") if (lines := frame.splitlines())]


@pytest.mark.parametrize("stream", [False, True], ids=["json", "sse"])
async def test_live_chart_grant_and_revoke_split_cached_prompt_and_output(entry, monkeypatch, stream):
    client, policy = entry
    body = payload(chart_type="LINE", x_dim="time", y_metric="revenue", series_values=[10000, 78123],
                   series_labels=["甲", "乙"], permission_tier="finance_visible")
    request_headers = {**headers(role="viewer", stream=stream), "X-User-Role": "finance_manager",
                       "X-User-Id": "8675309", "X-SmartBI-Price-View": "true"}
    prompts = []

    async def model(_slot, request):
        prompt = request["messages"][1]["content"]
        prompts.append(prompt)
        finding = "乙达到78123元，需核对本期变化。" if policy.allowed else "乙占88.7%，可核对统计范围。"
        return {"choices": [{"message": {"content": json.dumps({"finding": finding}, ensure_ascii=False)},
                             "finish_reason": "stop"}]}

    monkeypatch.setattr(llm_router, "call_chain", model)

    async def analyse():
        response = await client.post(PATH, json=body, headers=request_headers)
        final = dict(_events(response))["final"] if stream else response.json()
        assert final["success"] and final["data"]
        return final["data"]

    hidden = await analyse()
    assert "78123" not in str(hidden) and not hidden["cacheHit"]
    assert "68123" not in prompts[0] and "growthRate" in prompts[0]
    policy.allowed = True
    visible = await analyse()
    assert "78123元" in visible["finding"] and not visible["cacheHit"]
    assert "changeAmt: 68123" in prompts[1]
    assert (await analyse())["cacheHit"]
    policy.allowed = False
    assert await analyse() == {**hidden, "cacheHit": True}
    policy.available = False
    assert await analyse() == {**hidden, "cacheHit": True}
    assert len(prompts) == 2 and len(policy.calls) == 5


async def test_live_chart_model_currency_rejected_before_sse_or_cache(entry, monkeypatch):
    client, _ = entry
    body = payload(y_metric="cost")
    reply = {"choices": [{"message": {"content": '{"finding":"甲占60.0%，总成本为九万八千元。"}'},
                          "finish_reason": "stop"}]}
    model = AsyncMock(return_value=reply)
    monkeypatch.setattr(llm_router, "call_chain", model)
    for _ in range(2):
        response = await client.post(PATH, json=body, headers=headers(role="viewer", stream=True))
        assert "九万八千" not in response.text
        final = dict(_events(response))["final"]["data"]
        assert final["source"] == "rules" and not final["cacheHit"] and not final.get("cacheToken")
    assert model.await_count == 2


async def test_live_chart_deterministic_mode_never_persists_or_serves_absolute_amount(entry, monkeypatch):
    client, _ = entry
    monkeypatch.setenv("CHART_INSIGHT_DETERMINISTIC_FIRST", "1")
    capture = AsyncMock()
    monkeypatch.setattr(chart_insight_service, "persist_distillation_sample", capture)
    model = AsyncMock(return_value={"choices": [{"message": {"content": '{"finding":"甲占79.1%。"}'},
                                                "finish_reason": "stop"}]})
    monkeypatch.setattr(llm_router, "call_chain", model)
    body = payload(chart_type="RADAR", x_dim="other", y_metric="revenue", series_values=[78123, 20650])
    for warm in (False, True):
        response = await client.post(PATH, json=body, headers=headers(role="viewer"))
        assert "78123" not in response.text and "20650" not in response.text
        assert response.json()["data"]["cacheHit"] is warm
    model.assert_awaited_once()
    capture.assert_awaited_once()
    assert "78123" not in capture.await_args.kwargs["input_text"]
    assert "78123" not in str(model.await_args.args[1])


@pytest.mark.parametrize("source", ["body", "upload"])
async def test_live_general_chat_grant_revoke_and_project_input(entry, monkeypatch, source):
    client, policy = entry
    rows = [{"产品": "甲", "产品名称": "售价会员专享限时优惠活动特选高蛋白新品双人套餐99.9",
             "渠道": "98.8 special campaign member price", "产量": 73,
             "销售额": 78123, "材料成本": 54321, "未识别数值": 72489}]
    seen = []

    async def restricted_model(_self, prompt):
        seen.append(prompt)
        return "甲的产量为73件，可核对记录。"

    async def completed(coro):
        return await coro, "stop"

    async def permitted_model(_self, data, **_kwargs):
        seen.append(data)
        return {"summary": "本期销售额 78123 元。", "method": "rules", "insights": []}

    monkeypatch.setattr(chat.InsightGenerator, "generate_text_analysis", restricted_model)
    monkeypatch.setattr(chat.InsightGenerator, "generate_insights", permitted_model)
    monkeypatch.setattr(chat, "text_with_finish_reason", completed)
    body = {"query": "分析经营情况", "context": {"store_name": "已报金额 71234 元"}}
    if source == "body":
        body["data"] = rows
    else:
        body["sheet_id"] = "77"

        @asynccontextmanager
        async def acquire():
            async def fetchrow(sql, upload, factory):
                assert "id = $1 AND factory_id = $2" in sql and (upload, factory) == (77, FACTORY)
                return {"id": 77}

            async def fetch(sql, upload, factory):
                assert "u.factory_id = $2" in sql and (upload, factory) == (77, FACTORY)
                return [{"row_data": json.dumps(row, ensure_ascii=False)} for row in rows]

            yield SimpleNamespace(fetchrow=fetchrow, fetch=fetch)

        monkeypatch.setattr("smartbi.config.get_pg_pool", AsyncMock(return_value=SimpleNamespace(acquire=acquire)))
    path = "/api/chat/general-analysis"
    auth = headers(role="viewer")
    hidden = (await client.post(path, json=body, headers=auth)).json()
    assert hidden["answer"].startswith("甲的产量为73件") and not hidden["cacheHit"]
    assert "73" in seen[0] and all(str(value) not in seen[0] for value in (78123, 54321, 72489, 71234, "99.9", "98.8"))

    policy.allowed = True
    visible = (await client.post(path, json=body, headers=auth)).json()
    assert "78123 元" in visible["answer"]
    assert seen[1][0]["销售额"] == 78123
    policy.allowed = False
    response = await client.post(path + "-stream", json=body, headers=auth)
    done = dict(_events(response))["done"]
    assert done["answer"] == hidden["answer"] and done["cacheHit"]
    assert all(str(value) not in response.text for value in (78123, 54321, 72489, 71234))
    assert len(seen) == 2 and rows[0]["销售额"] == 78123
    vote = await client.post("/api/smartbi/analysis-feedback", headers=auth, json={"cache_token": done["cacheToken"]})
    assert vote.json() == {"success": True, "data": {"invalidated": True}}


async def test_live_general_chat_rejects_generated_number_in_all_sse_frames(entry, monkeypatch):
    client, _ = entry
    async def dangerous_answer(coro):
        await coro
        return "该业务总计 98765.", "stop"

    dangerous = AsyncMock(side_effect=dangerous_answer)
    monkeypatch.setattr(chat, "text_with_finish_reason", dangerous)
    from services.insight_generator import InsightGenerator
    monkeypatch.setattr(InsightGenerator, "generate_text_analysis", AsyncMock(return_value="unused"))
    for _ in range(2):
        response = await client.post("/api/chat/general-analysis-stream", headers=headers(role="viewer"),
                                     json={"query": "分析经营情况", "data": [{"产量": 73, "总额": 98765}]})
        events = dict(_events(response))
        assert "98765" not in response.text
        assert "仅分析非金额经营数据" in events["chunk"]
        assert not events["done"]["cacheHit"] and not events["done"]["cacheToken"]
    assert dangerous.await_count == 2
