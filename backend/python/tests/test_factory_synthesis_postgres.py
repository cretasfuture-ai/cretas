"""Real PostgreSQL contracts for the synthesis and factory ask HTTP routes."""
from datetime import date, datetime, timedelta, timezone
import json
import os
from types import SimpleNamespace
from urllib.parse import urlparse
from uuid import uuid4
from unittest.mock import AsyncMock

import asyncpg
import jwt
import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from auth_middleware import JWTAuthMiddleware
from smartbi import config
from smartbi.agent import synthesis_engine
from smartbi.api import chat, financial_dashboard, synthesis
from smartbi.services import external_production
from smartbi.services.factory_charts import (
    captured_sources, conversation, conversation_store, detail_store, finance_sources, operational_sources,
    settled_sources, sources, trusted_business_sources,
)
from tests.analysis_cache_fixtures import analysis_cache  # noqa: F401


FACTORY = "NATIVE-SYNTHESIS-FIXTURE"
OTHER = "OTHER-SYNTHESIS-FIXTURE"
RESTAURANT = "DINING-SYNTHESIS-FIXTURE"
BLACKLAKE = "EXTERNAL-SYNTHESIS-FIXTURE"
SECRET = "test-factory-synthesis-secret-not-a-credential"
OCTOBER = (date(2026, 10, 1), date(2026, 10, 31))
PATH = "/api/smartbi/synthesis/comprehensive"
CHAT = "/api/chat/general-analysis-stream"
ASK = "/api/smartbi/financial-dashboard/factory-analysis"


def headers(factory=FACTORY, locale="zh-CN"):
    token = jwt.encode({"sub": "fixture", "userId": 48, "factoryId": factory, "role": "viewer",
                        "exp": datetime.now(timezone.utc) + timedelta(minutes=5)}, SECRET, algorithm="HS256")
    return {"Authorization": f"Bearer {token}", "Accept-Language": locale}


def done(response):
    frames = [(frame.splitlines()[0][7:], json.loads(frame.splitlines()[1][6:]))
              for frame in response.text.strip().split("\n\n")]
    assert not [data for event, data in frames if event == "error"], frames
    result = dict(frames)["done"]
    assert result["answer"] == "".join(data for event, data in frames if event == "chunk")
    return result, frames


@pytest.fixture
async def pg(monkeypatch, analysis_cache):
    dsn = os.getenv("SMARTBI_PG_DSN")
    if not dsn:
        if os.getenv("CI"):
            pytest.fail("The Python Gate must provision its disposable PostgreSQL")
        pytest.skip("Run with scripts/ci/run-with-test-postgres.sh")
    assert urlparse(dsn).hostname in {"127.0.0.1", "::1", "localhost"}
    admin = await asyncpg.connect(dsn)
    name = "factory_syn_" + uuid4().hex
    role = name + "_reader"
    pool = None
    try:
        await admin.execute(f"""
            CREATE SCHEMA {name};
            CREATE ROLE {role} NOLOGIN NOBYPASSRLS;
            SET search_path TO {name};
            CREATE TABLE factories (id text PRIMARY KEY, type text NOT NULL);
            CREATE TABLE factory_external_integrations (factory_id text, external_system text, status text);
            CREATE TABLE external_source_snapshots (factory_id text, external_system text, dataset text);
            CREATE TABLE fact_production_batch (
                factory_id text, source_pk text, batch_number text, product_type_id text,
                product_name text, unit text, planned_qty numeric, actual_qty numeric, good_qty numeric,
                defect_qty numeric, updated_at timestamptz DEFAULT now(), stat_date date, status text,
                total_cost numeric DEFAULT 900007, PRIMARY KEY (factory_id, source_pk)
            );
            CREATE TABLE external_production_snapshot_state (
                factory_id text, source_system text, snapshot_id text, snapshot_collected_at timestamptz
            );
            CREATE TABLE fact_external_production_daily (
                factory_id text, source_system text, report_date date, product_code text,
                product_name text, process_name text, unit text, good_qty numeric,
                defect_qty numeric, report_count integer
            );
            GRANT USAGE ON SCHEMA {name} TO {role};
            GRANT SELECT ON ALL TABLES IN SCHEMA {name} TO {role};
            REVOKE SELECT ON fact_production_batch FROM {role};
            GRANT SELECT (factory_id, source_pk, batch_number, product_type_id, product_name, unit,
                          planned_qty, actual_qty, good_qty, defect_qty, updated_at, stat_date, status)
                ON fact_production_batch TO {role};
        """)
        for table in ("fact_production_batch", "fact_external_production_daily", "external_production_snapshot_state"):
            await admin.execute(f"""
                ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;
                ALTER TABLE {table} FORCE ROW LEVEL SECURITY;
                CREATE POLICY tenant_read ON {table} FOR SELECT TO {role}
                USING (factory_id = current_setting('app.factory_id', true));
            """)
        await admin.executemany("INSERT INTO factories VALUES ($1, $2)", [
            (FACTORY, "FACTORY"), (OTHER, "FACTORY"), (BLACKLAKE, "FACTORY"), (RESTAURANT, "RESTAURANT"),
        ])
        await admin.executemany("""
            INSERT INTO fact_production_batch
            (factory_id, source_pk, batch_number, product_type_id, product_name, unit,
             planned_qty, actual_qty, good_qty, defect_qty, stat_date, status)
            VALUES ($1, $2, $2, $3, $4, $5, $6, $6, $7, $6::numeric - $7::numeric, $8, $9)
        """, [
            (FACTORY, "b1", "one", "Alpha", "kg", 1000, 900, date(2026, 10, 1), "COMPLETED"),
            (FACTORY, "b2", "two", "Beta", "kg", 300, 294, date(2026, 10, 31), "COMPLETED"),
            (FACTORY, "b3", "two", "Beta", "盒", 20, 18, date(2026, 10, 31), "COMPLETED"),
            (FACTORY, "future", "two", "Beta", "kg", 765432, 765432, date(2026, 11, 1), "COMPLETED"),
            (FACTORY, "draft", "two", "Beta", "kg", 654321, 654321, date(2026, 10, 31), "IN_PROGRESS"),
            (OTHER, "b1", "one", "Other private product", "kg", 919191, 919191, date(2026, 10, 31), "COMPLETED"),
            (BLACKLAKE, "b1", "one", "Native replica", "kg", 888888, 888888, date(2026, 10, 31), "COMPLETED"),
            (RESTAURANT, "b1", "one", "Restaurant old batch", "kg", 777777, 777777, date(2026, 10, 31), "COMPLETED"),
        ])
        await admin.execute("""
            INSERT INTO factory_external_integrations VALUES ($1, 'blacklake', 'ACTIVE');
        """, BLACKLAKE)
        await admin.execute("""
            INSERT INTO external_production_snapshot_state VALUES ($1, 'blacklake', 'snap-1', '2026-11-02 08:00+08')
        """, BLACKLAKE)
        await admin.execute("""
            INSERT INTO fact_external_production_daily VALUES
                ($1, 'blacklake', '2026-10-02', 'A', 'Alpha', '成品入库', 'kg', 120, 4, 2),
                ($1, 'blacklake', '2026-10-03', 'A', 'Alpha', '成品入库', 'kg', 180, 6, 3),
                ($1, 'blacklake', '2026-10-03', 'A', 'Alpha', '出料', 'kg', 333333, 2, 1),
                ($1, 'blacklake', '2026-08-03', 'A', 'Alpha', '出料', 'kg', 444444, 2, 1)
        """, BLACKLAKE)

        async def as_reader(conn):
            await conn.execute(f"SET ROLE {role}")

        pool = await asyncpg.create_pool(dsn, min_size=1, max_size=3, setup=as_reader,
                                         server_settings={"search_path": name})

        async def get_pool():
            return pool

        monkeypatch.setattr(config, "get_pg_pool", get_pool)
        monkeypatch.setattr(config, "get_cretas_pool", get_pool)
        monkeypatch.setattr(synthesis, "get_pg_pool", get_pool)
        monkeypatch.setattr(external_production, "business_today", lambda: date(2026, 11, 23))
        monkeypatch.setattr(synthesis, "business_today", external_production.business_today)
        monkeypatch.setattr(synthesis, "can_view_insight_prices", AsyncMock(return_value=False))
        monkeypatch.setattr(chat, "can_view_insight_prices", synthesis.can_view_insight_prices)
        monkeypatch.setattr(conversation_store, "_STORE", conversation_store.MemoryConversationStore())
        # Isolate unrelated ask datasets. The original production loader, date
        # resolution, candidate engine and answer renderer all run below.
        for module in (finance_sources, operational_sources, captured_sources, settled_sources, trusted_business_sources):
            monkeypatch.setattr(module, "load", AsyncMock(return_value=([], [], [])))
        async def register_details(candidates, *_args):
            return candidates

        monkeypatch.setattr(detail_store, "register_shared", register_details)
        app = FastAPI()
        app.add_middleware(JWTAuthMiddleware, jwt_secret=SECRET)
        app.include_router(synthesis.router, prefix="/api/smartbi")
        app.include_router(chat.router, prefix="/api/chat")
        app.include_router(financial_dashboard.router, prefix="/api/smartbi/financial-dashboard")
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            yield client, admin
    finally:
        if pool is not None:
            await pool.close()
        await admin.execute(f"DROP SCHEMA IF EXISTS {name} CASCADE; DROP ROLE IF EXISTS {role}")
        await admin.close()


@pytest.mark.asyncio
async def test_native_ask_and_synthesis_share_completed_batch_rows(pg, monkeypatch):
    client, _ = pg
    observed = []
    read = sources.load_completed_batch_rows

    async def read_with_evidence(factory_id, start, end):
        result = await read(factory_id, start, end)
        observed.append(((factory_id, start, end), [dict(row) for row in result]))
        return result

    async def select_output(_question, catalog, *args, **kwargs):
        return [item["id"] for item in catalog
                if item["familyId"] == "production.output" and item["chartType"] == "line"], {"mode": "ai"}

    monkeypatch.setattr(sources, "load_completed_batch_rows", read_with_evidence)
    monkeypatch.setattr(conversation, "plan", select_output)
    original = await client.post(ASK, headers=headers(), json={"question": "上个月产量是多少"})
    assert original.status_code == 200, original.text
    result = original.json()["data"]
    assert result["status"] == "answered", result
    assert [(item["value"], item["unit"]) for item in result["facts"]] == [("1,300", "kg")]
    args, rows = observed[0]
    assert args == (FACTORY, *OCTOBER)
    assert all(reading == (args, rows) for reading in observed)
    reads_from_ask = len(observed)
    new = await client.post(PATH, headers=headers(), json={"question": "综合分析上个月生产和工序转化率"})
    assert new.status_code == 200, new.text
    answer = new.json()["answer"]
    assert observed[reads_from_ask:] == [(args, rows)]
    kg_rows = [row for row in rows if row["单位"] == "kg"]
    assert f'已完成批次数 {len(rows)}' in answer
    assert f'实际产量 {sum(row["产量"] for row in kg_rows):,f} kg' in answer
    assert f'良品量 {sum(row["良品数"] for row in kg_rows):,f} kg' in answer
    assert "不良量 106 kg" in answer and "批次出成率（良品÷实际产量） 91.8462%" in answer
    assert "实际产量 20 盒" in answer and "批次出成率（良品÷实际产量） 90%" in answer
    assert "产品产量排名" in answer and "Alpha · 1,000 kg" in answer
    assert "按日产量 · 2026-10-01 · 1,000 kg / 2026-10-31 · 300 kg" in answer
    assert "工序投入产出页" in answer and "2026-10-01 至 2026-10-31" in answer
    assert new.json()["fact_check"] == {"violations": [], "production_source": "fact_production_batch"}
    assert not any(word in answer for word in ("POS", "菜品", "门店", "客流", "翻台", "达标", "正常", "异常"))


@pytest.mark.asyncio
@pytest.mark.parametrize(("locale", "question", "empty", "value"), [
    ("zh-CN", "综合分析 2026-10", "该期间没有生产记录", "良品量 1,194 kg"),
    ("en-US", "Comprehensive analysis for October 2026", "no production records", "Good output 1,194 kg"),
    ("it-IT", "Analisi complessiva per ottobre 2026", "Nessuna registrazione di produzione", "Quantità conforme 1194 kg"),
])
async def test_synthesis_locales_empty_and_restricted_chat(pg, locale, question, empty, value):
    client, _ = pg
    auth = headers(locale=locale)
    result, frames = done(await client.post(CHAT, headers=auth, json={"query": question}))
    assert value in result["answer"]
    if locale == "it-IT":
        assert "91,8462%" in result["answer"] and "scatole" in result["answer"]
    assert result["source"] == "comprehensive_synthesis" and result["fact_check"]["violations"] == []
    assert all("900007" not in str(frame) for frame in frames)
    response = await client.post(PATH + "-stream", headers=auth, json={
        "question": question, "start_date": "2026-09-01", "end_date": "2026-09-30",
    })
    answer = done(response)[0]["answer"]
    assert empty in answer and all(day in answer for day in ("2026-09-01", "2026-09-30"))
    assert " 0 kg" not in answer and "POS" not in answer
    assert synthesis.can_view_insight_prices.await_count == 2


@pytest.mark.asyncio
async def test_tenant_isolation_and_updated_facts_invalidate_cache(pg):
    client, admin = pg
    body = {"question": "综合分析 2026-10"}
    first = (await client.post(PATH, headers=headers(), json=body)).json()
    assert "良品量 1,194 kg" in first["answer"] and not first["cacheHit"]
    assert "Other private product" not in first["answer"] and "919,191" not in first["answer"]
    other = (await client.post(PATH, headers=headers(OTHER), json=body)).json()
    assert "919,191 kg" in other["answer"] and "Alpha" not in other["answer"]
    assert (await client.post(PATH, headers=headers(), json={**body, "factory_id": OTHER})).status_code == 403
    again = (await client.post(PATH, headers=headers(), json=body)).json()
    assert again["cacheHit"] and again["cacheToken"] == first["cacheToken"]
    await admin.execute("UPDATE fact_production_batch SET updated_at = now() WHERE source_pk = 'b1'")
    assert (await client.post(PATH, headers=headers(), json=body)).json()["cacheHit"]
    await admin.execute("UPDATE fact_production_batch SET good_qty = 920 WHERE factory_id = $1 AND source_pk = 'b1'", FACTORY)
    after = (await client.post(PATH, headers=headers(), json=body)).json()
    assert not after["cacheHit"] and after["cacheToken"] != first["cacheToken"]
    assert "良品量 1,214 kg" in after["answer"]


@pytest.mark.asyncio
async def test_external_ask_and_synthesis_use_only_configured_snapshot(pg, monkeypatch):
    client, admin = pg
    unexpected_native = AsyncMock(side_effect=AssertionError("Configured Blacklake cannot read native production"))
    monkeypatch.setattr(sources, "load_completed_batch_rows", unexpected_native)
    auth = headers(BLACKLAKE)
    ask = (await client.post(ASK, headers=auth, json={"question": "2026年10月良品量"})).json()["data"]
    assert ask["sourceLabel"] == "黑湖" and "300 kg" in ask["answer"]
    body = {"question": "综合分析2026年10月"}
    first = (await client.post(PATH, headers=auth, json=body)).json()
    assert "良品量 300 kg" in first["answer"] and "不良量 10 kg" in first["answer"]
    assert "2026-11-02 08:00" in first["answer"] and "2026-10-01 至 2026-10-31" in first["answer"]
    assert "黑湖数据没有投入量，无法计算转化率" in first["answer"]
    assert not any(label in first["answer"] for label in ("Native replica", "888,888", "333,333", "已完成批次数"))
    assert first["fact_check"]["production_source"] == "blacklake-production"
    await admin.execute("UPDATE external_production_snapshot_state SET snapshot_collected_at = '2026-11-03 08:00+08'")
    after = (await client.post(PATH, headers=auth, json=body)).json()
    assert not after["cacheHit"] and "2026-11-03 08:00" in after["answer"]
    empty = (await client.post(PATH, headers=auth, json={"question": "综合分析2026年9月"})).json()
    assert "该期间没有生产记录" in empty["answer"] and "黑湖" in empty["answer"]
    stages_only = (await client.post(PATH, headers=auth, json={"question": "综合分析2026年8月"})).json()
    assert "有工序报工，但没有成品入库记录" in stages_only["answer"] and "444,444" not in stages_only["answer"]
    await admin.execute("DELETE FROM external_production_snapshot_state")
    unsynced = (await client.post(PATH, headers=auth, json=body)).json()
    assert "尚未同步" in unsynced["answer"] and "没有生产记录" not in unsynced["answer"]
    unexpected_native.assert_not_awaited()


@pytest.mark.asyncio
async def test_real_pg_restaurant_classification_keeps_old_response(pg, monkeypatch):
    client, _ = pg
    monkeypatch.setattr(synthesis_engine.ComprehensiveSynthesisEngine, "_synthesize_production",
                        AsyncMock(side_effect=AssertionError("Restaurant must stay on the previous code path")))
    legacy_engine = synthesis.ComprehensiveSynthesisEngine
    monkeypatch.setattr(synthesis_engine.AgentBudgetTracker, "check_budget",
                        AsyncMock(return_value=SimpleNamespace(blocked=True, tokens_used=0, tokens_cap=10)))
    monkeypatch.setattr(legacy_engine, "_build_factbook",
                        AsyncMock(return_value=synthesis_engine.FactBook(finance={"bill_count": 73})))
    body = {"question": "综合分析经营", "start_date": "2026-10-01", "end_date": "2026-10-31"}
    response = await client.post(PATH, headers=headers(RESTAURANT), json=body)
    assert response.status_code == 200, response.text
    actual = response.json()
    original = await legacy_engine(None, can_view_prices=False).synthesize(
        RESTAURANT, body["question"], OCTOBER, allow_legacy_cache=False,
    )
    assert actual["answer"] == original.answer
    assert "订单数 73" in actual["answer"] and "777,777" not in actual["answer"]
    legacy_engine._synthesize_production.assert_not_awaited()
