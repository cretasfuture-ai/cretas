"""The same sales data must follow the persisted tenant type at write and read."""
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from starlette.requests import Request

from common.smartbi_analysis_cache import AnalysisScope
from smartbi.api import gold_reads
from smartbi.services.materialized_analytics import llm_materializer, materializer, tenant_profile
from smartbi.services.materialized_analytics.schema import Domain
from smartbi.services.materialized_analytics.templates.base import TemplateResult
from smartbi_compat.tenant import TenantType


@asynccontextmanager
async def _context(value=None):
    yield value


class UploadConnection:
    async def fetchrow(self, query, upload_id):
        assert "smart_bi_pg_excel_uploads" in query and upload_id == 5306
        return {"factory_id": "F006", "row_count": 4}

    async def fetch(self, query, upload_id):
        assert "smart_bi_pg_field_definitions" in query and upload_id == 5306
        return [
            {"original_name": "订单日期", "is_time": True},
            {"original_name": "产品名称", "is_dimension": True},
            {"original_name": "销售金额", "is_measure": True},
        ]

    def transaction(self):
        return _context()

    async def cursor(self, query, upload_id, *, prefetch):
        assert "smart_bi_dynamic_data" in query and upload_id == 5306
        for i, amount in enumerate((100, 1000, 900, 950)):
            yield {"row_data": {
                "订单日期": (date(2026, 8, 3) + timedelta(days=i)).isoformat(),
                "产品名称": "调味食品", "销售金额": amount,
            }}


@pytest.mark.asyncio
@pytest.mark.parametrize(("tenant_type", "domain", "restaurant"), [
    (TenantType.FACTORY, Domain.UNKNOWN, False),
    (TenantType.RESTAURANT, Domain.RESTAURANT, True),
    (TenantType.BRANCH, Domain.RESTAURANT, True),
])
async def test_upload_templates_and_prompts_follow_tenant_metadata(monkeypatch, tenant_type, domain, restaurant):
    lookup = AsyncMock(return_value={"type": tenant_type.value})
    conn = SimpleNamespace(fetchrow=lookup)
    monkeypatch.setattr(tenant_profile, "get_cretas_pool", AsyncMock(
        return_value=SimpleNamespace(acquire=lambda: _context(conn)),
    ))
    ctx = {}
    pool = SimpleNamespace(acquire=lambda: _context(UploadConnection()))
    results = await materializer.materialize_upload(pool, 5306, _out_ctx=ctx)
    lookup.assert_awaited_once_with("SELECT type FROM factories WHERE id = $1", "F006")
    assert ctx["schema"].domain is domain
    trend = next(item for item in results if item.code == "monthly_trend")
    assert trend.applies
    assert ("套餐" in trend.insight_text) is restaurant
    assert ("餐饮经营" in llm_materializer.system_role_for(ctx["schema"].domain.value)) is restaurant
    assert ("店长" in llm_materializer._build_prompt([], ctx["schema"].domain.value)) is restaurant


def _stored_row(domain, version, insight):
    return {
        "upload_id": 5306,
        "template_code": "monthly_trend",
        "domain": domain,
        "schema_version": version,
        "analysis_type": "materialized:monthly_trend",
        "analysis_result": {"data": {"freq": "W"}},
        "chart_configs": [{"type": "line"}],
        "kpi_values": {"peak_value": 11166.96},
        "insights": [insight],
        "created_at": datetime(2026, 11, 5),
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["latest", "pinned", "by-upload"])
async def test_dashboard_rejects_old_narrative_and_reuses_refreshed_row(monkeypatch, mode):
    old_insight = "低谷期是客流空窗，建议特价套餐"
    refreshed = "先核对低谷周的客户订单与交付批次"
    rows = [_stored_row("restaurant", 1, old_insight)]
    fetch = AsyncMock(side_effect=lambda query, *_: (
        [{"template_code": "monthly_trend"}] if "SELECT DISTINCT template_code" in query else rows
    ))
    pool = SimpleNamespace(acquire=lambda: _context(SimpleNamespace(fetch=fetch)))
    monkeypatch.setattr(gold_reads, "get_pg_pool", AsyncMock(return_value=pool))
    monkeypatch.setattr(gold_reads, "get_factory_id", lambda: "F006")
    monkeypatch.setattr(gold_reads, "materialization_tenant_type", AsyncMock(return_value=TenantType.FACTORY))
    monkeypatch.setattr(gold_reads, "can_view_insight_prices", AsyncMock(return_value=True))
    schedule = Mock()
    monkeypatch.setattr(gold_reads, "schedule_stale_template_refresh", schedule)
    request = Request({"type": "http", "headers": [], "state": {"role": "factory_super_admin"}})
    params = {
        "upload_id": 5306 if mode != "latest" else None,
        "template_code": None,
        "template_codes": "monthly_trend" if mode != "by-upload" else None,
        "factory_id": "F006",
    }

    result = await gold_reads.get_analysis_results(request, **params)
    item, = result["items"]
    assert item["insights"] == []
    assert item["kpi_values"] == rows[0]["kpi_values"]
    assert item["chart_configs"] == rows[0]["chart_configs"]
    schedule.assert_called_once_with("F006", 5306)

    # Same data, refreshed under the factory prompt. Subsequent reads reuse it.
    rows[:] = [_stored_row("unknown", tenant_profile.TEMPLATE_SCHEMA_VERSION, refreshed)]
    for _ in range(2):
        result = await gold_reads.get_analysis_results(request, **params)
        assert result["items"][0]["insights"] == [refreshed]
    schedule.assert_called_once_with("F006", 5306)

    # Even a current cache cannot establish its tenant type during an outage.
    gold_reads.materialization_tenant_type.side_effect = ConnectionRefusedError
    projection = gold_reads.can_view_insight_prices
    projection.reset_mock()
    result = await gold_reads.get_analysis_results(request, **params)
    item, = result["items"]
    assert item["insights"] == []
    assert item["analysis_result"] == rows[0]["analysis_result"]
    assert item["kpi_values"] == rows[0]["kpi_values"]
    assert item["chart_configs"] == rows[0]["chart_configs"]
    projection.assert_awaited_once_with(request)
    schedule.assert_called_once_with("F006", 5306)

    # Identical v1 cached restaurant row remains valid for restaurant tenants.
    gold_reads.materialization_tenant_type.side_effect = None
    gold_reads.materialization_tenant_type.return_value = TenantType.RESTAURANT
    rows[:] = [_stored_row("restaurant", 1, old_insight)]
    result = await gold_reads.get_analysis_results(request, **params)
    assert result["items"][0]["insights"] == [old_insight]
    schedule.assert_called_once_with("F006", 5306)


@pytest.mark.asyncio
async def test_llm_cache_reuses_same_data_and_separates_tenant_type_and_version(monkeypatch):
    settings = SimpleNamespace(llm_api_key="test-key")
    monkeypatch.setattr("config.get_settings", lambda: settings)
    store = {}

    @asynccontextmanager
    async def cache(key):
        async def save(payload):
            store[key] = payload

        yield SimpleNamespace(
            entry=SimpleNamespace(hit=key in store, value=store.get(key)),
            store=save,
        )

    generate = AsyncMock(return_value="已核对客户订单")
    monkeypatch.setattr(llm_materializer, "analysis_result", cache)
    monkeypatch.setattr(llm_materializer, "_generate_materialized_insights", generate)
    scope = AnalysisScope("F006", "system:materialization")

    async def run(tenant_type):
        return await llm_materializer.generate_llm_insights(
            [TemplateResult(code="monthly_trend", title="时间趋势", data={})],
            "unknown", factory_id="F006", cache_scope=scope, data_version=5306,
            tenant_type=tenant_type,
        )

    assert await run("FACTORY") == await run("FACTORY") == "已核对客户订单"
    assert generate.await_count == 1
    await run("CENTRAL_KITCHEN")
    assert generate.await_count == 2
    monkeypatch.setattr(llm_materializer, "TEMPLATE_SCHEMA_VERSION", tenant_profile.TEMPLATE_SCHEMA_VERSION + 1)
    await run("FACTORY")
    assert generate.await_count == 3
