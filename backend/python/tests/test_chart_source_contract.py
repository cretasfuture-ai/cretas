"""Trust and response contracts for server-originated chart facts."""
import json
from dataclasses import replace
from datetime import date, datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pandas as pd
import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from auth_middleware import JWTAuthMiddleware
from smartbi.api import chart_insight, financial_dashboard
from smartbi.services.insights import chart_facts, chart_insight_service
from smartbi.services.insights.chart_source import ChartMeasure, match_upload_chart
from tests.analysis_cache_fixtures import analysis_cache  # noqa: F401
from tests.test_chart_insight_answer_cache import FACTORY, PATH, SECRET, headers, payload


def context(values, labels, **options):
    return chart_insight_service.ChartInsightContext(
        "LINE", "time", "quantity", "sum", "factory", "", "finance_visible", FACTORY,
        values, labels, series_unit="kg", **options,
    )


def test_missing_provenance_is_never_operating():
    raw = context([78123, 20000], ["华南", "华东"], source_class="unknown")
    assert {f.relation for f in chart_facts.build_facts(raw)} == {"highest", "lowest"}
    assert all(f.unit == "" for f in chart_facts.build_facts(raw))
    assert not chart_facts.build_facts(replace(raw, permission_tier="finance_hidden"))
    assert chart_insight_service.CHART_PROMPT_VERSION == "chart-insight-v6-source"


def test_calendar_and_neutral_direction():
    chart = context([60, 20, 30], ["2026-03", "2026-01", "2026-02"])
    facts = {fact.relation: fact for fact in chart_facts.build_facts(chart)}
    assert facts["first_last_difference"].value == 40
    assert facts["adjacent_difference"].value == 30
    unknown = replace(chart, series_labels=["甲月", "乙月", "丙月"])
    assert not any(f.periods and len(f.periods) == 2 for f in chart_facts.build_facts(unknown))
    tiny = replace(chart, series_values=[10000, 10000.1], series_labels=["1月", "2月"])
    percentage = next(f for f in chart_facts.build_facts(tiny) if f.relation == "adjacent_percent")
    assert percentage.direction == "flat"
    assert "上升" not in chart_facts.render_fact(percentage, "zh-CN")


def test_program_prefix_once_and_no_subtotal_denominator():
    chart = context([30, 70, 100], ["华南", "华东", "合计"])
    facts = chart_facts.build_facts(replace(chart, x_dim="category"))
    prose = chart_facts.render_selection([(fact, "") for fact in facts], "zh-CN")
    assert prose.count("数量合计 · ") == 1 and "合计最高" not in prose
    assert not any(f.relation == "share" for f in facts)


def test_registry_must_reproduce_the_plot():
    frame = pd.DataFrame({"key": ["A", "A", "B"], "metric": [30, 41, 29]})
    field = {"original_name": "metric", "standard_name": "order_count", "agg_strategy": "sum"}
    dimensions = [{"original_name": "key", "is_time": False}]
    matched = match_upload_chart(frame, [], [field], dimensions, ["A", "B"], [71, 29])
    assert matched and matched.price_class == "operating" and matched.unit == "单"
    assert match_upload_chart(frame, [], [field], dimensions, ["A", "B"], [78123, 29]) is None
    assert match_upload_chart(frame, [], [field], dimensions, ["A", "B"], [35.5, 29]) is None


def test_stacked_total_requires_registered_breakdown_even_if_totals_match():
    frame = pd.DataFrame({"key": ["A", "A", "B", "B"], "group": ["G1", "G2", "G1", "G2"], "metric": [9, 5, 6, 17]})
    field = {"original_name": "metric", "standard_name": "order_count", "agg_strategy": "sum"}
    dim = {"original_name": "key", "is_time": False}
    stack_field = {"original_name": "group", "standard_name": "channel", "confirmed_standard": "channel",
                   "is_dimension": True, "is_time": False}
    groups = [("G1", [9, 6]), ("G2", [5, 17])]
    assert match_upload_chart(frame, [stack_field], [field], [dim], ["A", "B"], [14, 23], groups).stack_field == "group"
    assert match_upload_chart(frame, [], [field], [dim], ["A", "B"], [14, 23], groups) is None
    fake = [("G1", [8, 6]), ("G2", [6, 17])]
    assert match_upload_chart(frame, [stack_field], [field], [dim], ["A", "B"], [14, 23], fake) is None


@pytest.mark.parametrize("labels", [["78123", "20000"], ["78,123.00", "20,000.00"], ["−78.123,00", "20.000,00"]])
def test_raw_amounts_cannot_be_operating_categories(labels):
    frame = pd.DataFrame({"key": labels, "metric": [5, 2]})
    field = {"original_name": "metric", "standard_name": "order_count", "agg_strategy": "sum"}
    dimensions = [{"original_name": "key", "is_time": False}]
    assert match_upload_chart(frame, [], [field], dimensions, labels, [5, 2]) is None


@pytest.fixture
async def chart_endpoint(monkeypatch, analysis_cache):
    policy = AsyncMock(return_value=True)
    monkeypatch.setattr(chart_insight, "can_view_insight_prices", policy)
    monkeypatch.setattr(financial_dashboard, "can_view_insight_prices", policy)
    budget = SimpleNamespace(check_budget=AsyncMock(return_value=SimpleNamespace(blocked=False)),
                             consume=AsyncMock())
    service = chart_insight_service.ChartInsightService(pool=None, budget_tracker=budget)
    provider = AsyncMock(return_value={"selections": [{"id": "F1"}, {"id": "F2"}]})
    monkeypatch.setattr(service, "_call_llm", provider)
    monkeypatch.setattr(chart_insight, "_service", service)
    app = FastAPI()
    app.add_middleware(JWTAuthMiddleware, jwt_secret=SECRET)
    app.include_router(chart_insight.router, prefix="/api/smartbi")
    app.include_router(financial_dashboard.router, prefix="/api/smartbi/financial-dashboard")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client, policy, provider, budget, service


@pytest.mark.parametrize("stream", [False, True])
async def test_paid_generation_revoked_before_transport(chart_endpoint, stream):
    client, policy, provider, budget, _ = chart_endpoint

    async def revoke(_):
        policy.return_value = False
        return {"selections": [{"id": "F1"}]}

    provider.side_effect = revoke
    request = payload(dataset_id=None, series_values=[78123, 20000], y_metric="quantity")
    first = await client.post(PATH, json=request, headers=headers(stream=stream))
    assert "PERMISSION_DENIED" in first.text and "78,123" not in first.text
    denied = await client.post(PATH, json=request, headers=headers())
    assert denied.json()["code"] == "PERMISSION_DENIED"
    policy.return_value = True
    allowed = await client.post(PATH, json=request, headers=headers())
    assert allowed.json()["data"]["cacheHit"] and "78,123.00" in allowed.text
    provider.assert_awaited_once()
    budget.consume.assert_awaited_once()


async def test_revocation_during_source_resolution_stops_json_before_provider(chart_endpoint, monkeypatch):
    client, policy, provider, budget, _ = chart_endpoint

    async def resolve(*_):
        policy.return_value = False
        return ChartMeasure("revenue", "元", "monetary", "sum", False)

    monkeypatch.setattr(chart_insight, "resolve_upload_chart", resolve)
    response = await client.post(PATH, json=payload(series_values=[78123, 20000]), headers=headers())
    assert response.json()["code"] == "PERMISSION_DENIED" and "78123" not in response.text
    provider.assert_not_awaited()
    budget.consume.assert_not_awaited()


@pytest.mark.parametrize("daily", [True, False])
async def test_blacklake_query_replays_source_for_actor_without_price(chart_endpoint, monkeypatch, daily):
    client, policy, provider, _, _ = chart_endpoint
    policy.return_value = False
    collected = datetime(2026, 11, 20, tzinfo=timezone.utc)
    source = SimpleNamespace(collected_at=collected, rows=[
        {"report_date": date(2026, 11, day), "process_name": "成品入库", "unit": "KG",
         "product_code": code, "product_name": name, "good_qty": Decimal(value)}
        for day, code, name, value in [(18, "P1", "样品一", 10), (19, "P2", "样品二", 15)]
    ])
    loader = AsyncMock(return_value=source)
    monkeypatch.setattr("smartbi.services.external_production.load_external_production", loader)
    filters = [collected.isoformat(), "2026-11-18/2026-11-20", "KG"]
    request = payload(dataset_id=None, rules_only=True, series_values=[10, 15], business_query_id="blacklake_good_rank",
                      series_labels=["样品一 · P1", "样品二 · P2"])
    if daily:
        filters += ["成品入库", None]
        request.update(business_query_id="blacklake_good_daily", series_labels=["2026-11-18", "2026-11-19"])
    request["data_version"] = json.dumps(filters)
    answer = await client.post(PATH, json=request, headers=headers(stream=True))
    assert "event: preview" in answer.text and "event: final" in answer.text and "15.00 KG" in answer.text
    loader.assert_awaited_once_with(FACTORY, date(2026, 11, 18), date(2026, 11, 20))
    forged = await client.post(PATH, json=dict(request, series_values=[78123, 15]), headers=headers(stream=True))
    assert "PERMISSION_DENIED" in forged.text and "preview" not in forged.text and "78123" not in forged.text
    provider.assert_not_awaited()


@pytest.mark.parametrize("result", [None, {"selections": []}, chart_insight_service._IncompleteChartAnswer(), RuntimeError("78123")])
async def test_failed_model_is_temporarily_cached_without_exposing_token(chart_endpoint, monkeypatch, result):
    client, _, provider, budget, _ = chart_endpoint
    clock = SimpleNamespace(now=1_000.0)
    monkeypatch.setattr(chart_insight_service, "time", SimpleNamespace(time=lambda: clock.now))
    if isinstance(result, Exception):
        provider.side_effect = result
    else:
        provider.return_value = result
    request = payload(dataset_id=None)
    for _ in range(2):
        response = await client.post(PATH, json=request, headers=headers())
        assert response.json()["code"] == "RESULT_UNAVAILABLE"
        assert "cacheToken" not in response.text and "78123" not in response.text
    provider.assert_awaited_once()
    budget.consume.assert_awaited_once()
    clock.now += 31
    provider.side_effect = None
    provider.return_value = {"selections": [{"id": "F1"}]}
    assert (await client.post(PATH, json=request, headers=headers())).json()["data"]["finding"]
    assert provider.await_count == budget.consume.await_count == 2


async def test_chart_errors_and_manual_finance_do_not_echo_amounts(chart_endpoint, monkeypatch):
    client, policy, provider, _, service = chart_endpoint
    invalid = await client.post(PATH, json=payload(series_values=["78123 元", 2]), headers=headers())
    assert invalid.status_code == 422 and "78123" not in invalid.text
    assert invalid.json()["code"] == "INVALID_CHART_INPUT"
    monkeypatch.setattr(service, "get_insight", AsyncMock(side_effect=RuntimeError("78123")))
    crash = await client.post(PATH, json=payload(), headers=headers())
    assert crash.status_code == 500 and "78123" not in crash.text
    policy.return_value = False
    manual_model = AsyncMock()
    monkeypatch.setattr(financial_dashboard, "_analyze_chart", manual_model)
    denied = await client.post("/api/smartbi/financial-dashboard/analyze",
                               json={"chart_type": "line", "analysis_context": "78123 元"}, headers=headers())
    assert denied.status_code == 403 and json.loads(denied.content)["code"] == "PERMISSION_DENIED"
    manual_model.assert_not_awaited()
    provider.assert_not_awaited()


async def test_revocation_before_sse_preview_stops_generation(chart_endpoint, monkeypatch):
    client, policy, provider, _, _ = chart_endpoint
    policy.side_effect = [True, False]
    monkeypatch.setattr(chart_insight, "resolve_upload_chart", AsyncMock(
        return_value=ChartMeasure("quantity", "kg", "operating", "sum", True),
    ))
    response = await client.post(PATH, json=payload(chart_type="LINE", series_labels=["2026-01", "2026-02"]),
                                 headers=headers(stream=True))
    assert "event: preview" not in response.text
    assert "PERMISSION_DENIED" in response.text
    provider.assert_not_awaited()
