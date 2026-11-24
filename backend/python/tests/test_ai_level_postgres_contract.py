"""Actual PostgreSQL migrations, API writes, tenant RLS and meter idempotency."""
import asyncio
import os
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

import asyncpg
from fastapi.responses import StreamingResponse
from httpx import ASGITransport, AsyncClient
import pytest
import pytest_asyncio

from common import factory_secrecy, llm_metrics
from common.ai_level_context import LevelTurn, level_evidence, note_cache_hit
from smartbi.api import ai_levels as settings_api
from smartbi.services import ai_levels
from smartbi.tenant_ctx import set_pg_connection_tenant
from tests.test_ai_level_contract import FACTORY, OTHER, app_with_auth, auth_headers, catalog

DSN = os.getenv("SMARTBI_PG_DSN")
PYTHON = Path(__file__).resolve().parents[1]
JAVA_USAGE = (PYTHON.parent / "java/cretas-api/src/main/resources/db/flyway/"
              "V20260418_02__smart_bi_llm_usage.sql")
MIGRATIONS = PYTHON / "smartbi/database/migrations"
LEVELS = MIGRATIONS / "V20261124_01__ai_capability_levels.sql"
PREFIX = "/api/smartbi/ai-levels"


@pytest_asyncio.fixture
async def postgres(monkeypatch):
    if not DSN:
        pytest.skip("requires scripts/ci/run-with-test-postgres.sh")
    url = urlsplit(DSN)
    assert url.hostname in {"127.0.0.1", "localhost", "::1"}
    assert url.path.endswith("_test")
    root = await asyncpg.connect(DSN)
    schema = "level_" + uuid4().hex
    role = "level_app_" + uuid4().hex
    password = uuid4().hex
    pool = None
    try:
        server_version = await root.fetchval("SHOW server_version_num")
        assert int(server_version) >= 160000
        await root.execute(f'CREATE ROLE "{role}" LOGIN PASSWORD \'{password}\'')
        await root.execute(f'CREATE SCHEMA "{schema}"; GRANT USAGE ON SCHEMA "{schema}" TO "{role}"')
        await root.execute(f'SET search_path TO "{schema}", public')
        await root.execute(JAVA_USAGE.read_text(encoding="utf-8"))
        await root.execute("CREATE TABLE factories (id VARCHAR(50) PRIMARY KEY)")
        await root.execute("INSERT INTO factories VALUES ($1), ($2)", FACTORY, OTHER)
        await root.execute("INSERT INTO smart_bi_llm_usage (provider, model) VALUES ('existing', 'old')")
        await root.execute("ALTER TABLE smart_bi_llm_usage ENABLE ROW LEVEL SECURITY")
        await root.execute((MIGRATIONS / "V20260515_01__llm_usage_allow_internal_sentinel.sql").read_text("utf-8"))
        await root.execute(
            """CREATE POLICY tenant_select ON smart_bi_llm_usage FOR SELECT
               USING (factory_id = current_setting('app.factory_id', true));
               CREATE POLICY tenant_update ON smart_bi_llm_usage FOR UPDATE
               USING (factory_id = current_setting('app.factory_id', true))
               WITH CHECK (factory_id IS NOT NULL)"""
        )
        await root.execute(f'GRANT SELECT, INSERT ON smart_bi_llm_usage TO "{role}"; '
                           f'GRANT USAGE ON smart_bi_llm_usage_id_seq TO "{role}"; '
                           f'GRANT SELECT ON factories TO "{role}"')
        sql = LEVELS.read_text(encoding="utf-8").replace("TO smartbi_user", f'TO "{role}"')
        # Reapplying is harmless and historical usage is still readable.
        await root.execute(sql)
        await root.execute(sql)
        row = await root.fetchrow("SELECT turn_id, attempt_id FROM smart_bi_llm_usage WHERE provider='existing'")
        assert tuple(row) == (None, None)
        assert await root.fetchval("SELECT count(*) FROM smart_bi_ai_level_factory") == 0
        assert await root.fetchval("SELECT jsonb_array_length(config->'levels') FROM smart_bi_ai_level_catalog") == 3

        async def setup(connection):
            await connection.execute(f'SET search_path TO "{schema}", public')
            await set_pg_connection_tenant(connection)

        host = f"[{url.hostname}]" if ":" in url.hostname else url.hostname
        netloc = f"{role}:{password}@{host}" + (f":{url.port}" if url.port else "")
        pool = await asyncpg.create_pool(urlunsplit(url._replace(netloc=netloc)), setup=setup, min_size=1, max_size=4)

        async def test_pool():
            return pool

        monkeypatch.setattr(settings_api, "get_pg_pool", test_pool)
        monkeypatch.setattr(settings_api, "get_cretas_pool", test_pool)
        monkeypatch.setattr(ai_levels, "get_pg_pool", test_pool)
        yield root, pool
    finally:
        if pool is not None:
            await pool.close()
        await root.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        await root.execute(f'DROP ROLE IF EXISTS "{role}"')
        await root.close()


@pytest.mark.asyncio
async def test_policy_http_roles_and_real_pg_tenant_boundary(postgres):
    root, pool = postgres
    app = app_with_auth()
    app.include_router(settings_api.router)
    platform = auth_headers("PLATFORM", "super_admin")
    super_admin = auth_headers(FACTORY, "factory_super_admin")
    operator = auth_headers()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://policy") as client:
        assert (await client.put(f"{PREFIX}/catalog", headers=operator, json=catalog().model_dump())).status_code == 403
        assert (await client.put(f"{PREFIX}/catalog", headers=platform, json=catalog().model_dump())).status_code == 200
        removal = catalog().model_copy(update={"levels": catalog().levels[:2]})
        assert (await client.put(f"{PREFIX}/catalog", headers=platform, json=removal.model_dump())).status_code == 409
        assert (await client.put(f"{PREFIX}/factories/{FACTORY}", headers=platform,
                                 json={"default_level": "basic", "max_level": "standard"})).status_code == 200
        default = {"default_level": "standard"}
        assert (await client.put(f"{PREFIX}/factories/{OTHER}/default", headers=super_admin, json=default)).status_code == 403
        assert (await client.put(f"{PREFIX}/factories/{FACTORY}/default", headers=operator, json=default)).status_code == 403
        assert (await client.put(f"{PREFIX}/factories/{FACTORY}/default", headers=super_admin,
                                 json={"default_level": "advanced"})).status_code == 422
        assert await root.fetchval("SELECT default_level FROM smart_bi_ai_level_factory WHERE factory_id = $1", FACTORY) == "basic"
        assert (await client.put(f"{PREFIX}/factories/{FACTORY}/default", headers=super_admin, json=default)).status_code == 200
        assert await root.fetchval("SELECT default_level FROM smart_bi_ai_level_factory WHERE factory_id = $1", FACTORY) == "standard"

        async with pool.acquire() as connection, connection.transaction():
            await connection.execute("SELECT set_config('app.factory_id', $1, true)", OTHER)
            assert await connection.fetchval("SELECT COUNT(*) FROM smart_bi_ai_level_factory") == 0
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                await connection.execute("INSERT INTO smart_bi_ai_level_factory VALUES ($1, 'advanced','advanced')", FACTORY)
        assert (await client.delete(f"{PREFIX}/factories/{FACTORY}", headers=platform)).status_code == 200
        assert await root.fetchval("SELECT COUNT(*) FROM smart_bi_ai_level_factory") == 0


@pytest.mark.asyncio
async def test_duplicate_turn_and_attempt_writes_are_idempotent_in_real_pg(postgres, monkeypatch):
    root, pool = postgres
    queue = asyncio.Queue()
    monkeypatch.setattr(llm_metrics, "_enabled", True)
    monkeypatch.setattr(llm_metrics, "_usage_queue", queue)
    turn = LevelTurn(uuid4(), FACTORY, "upload", "advanced", "basic", "legacy", "invalid_level",
                     cache_hit=True, failed=True)
    llm_metrics.record_level_turn(turn, 200)
    summary = queue.get_nowait()
    attempt = {**summary, "provider": "fixture", "model": "fixture", "total_tokens": 17,
               "attempt_id": uuid4(), "cache_hit": False}
    legacy = {"provider": "legacy", "model": "fixture", "input_tokens": 0, "output_tokens": 0, "total_tokens": 0}

    async def retry():
        async with pool.acquire() as connection:
            await llm_metrics.write_usage_batch(connection, [summary, attempt])

    async with pool.acquire() as connection:
        await llm_metrics.write_usage_batch(connection, [legacy, summary, attempt])
    await asyncio.gather(retry(), retry(), retry())
    async with pool.acquire() as connection, connection.transaction():
        await connection.execute("SELECT set_config('app.factory_id', $1, true)", FACTORY)
        assert await connection.execute(
            "UPDATE smart_bi_llm_usage SET status_code=201 WHERE attempt_id=$1", attempt["attempt_id"],
        ) == "UPDATE 0"
    rows = await root.fetch("SELECT attempt_id, usage_failed, cache_hit, total_tokens FROM smart_bi_llm_usage "
                            "WHERE turn_id=$1 ORDER BY cache_hit DESC", turn.id)
    assert [tuple(row) for row in rows] == [(turn.id, True, True, 0), (attempt["attempt_id"], True, False, 17)]
    assert await root.fetchval("SELECT count(*) FROM smart_bi_llm_usage WHERE provider='legacy' AND factory_id IS NULL") == 1


@pytest.mark.asyncio
async def test_authenticated_post_failure_and_stream_retry_merge_one_real_turn(postgres, monkeypatch):
    root, pool = postgres
    await root.execute("UPDATE smart_bi_ai_level_catalog SET config=$1", catalog().model_dump_json())
    await root.execute("INSERT INTO smart_bi_ai_level_factory VALUES ($1, 'standard', 'basic')", FACTORY)
    queue = asyncio.Queue()
    monkeypatch.setattr(llm_metrics, "_enabled", True)
    monkeypatch.setattr(llm_metrics, "_usage_queue", queue)

    async def public_policy(_):
        return {}

    monkeypatch.setattr(factory_secrecy, "_read", public_policy)
    app = app_with_auth()

    @app.post("/api/chat/general-analysis")
    async def post():
        from fastapi.responses import JSONResponse
        return JSONResponse(status_code=503, content=level_evidence())

    @app.post("/api/chat/general-analysis-stream")
    async def stream():
        async def events():
            assert level_evidence()["actualLevel"] == "basic"
            note_cache_hit()
            yield 'event: done\ndata: {"success":true}\n\n'
        return StreamingResponse(events(), media_type="text/event-stream")

    headers = auth_headers(**{"X-AI-Level": "advanced", "X-AI-Turn-Id": str(uuid4())})
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://policy") as client:
        assert (await client.post("/api/chat/general-analysis", headers=headers)).status_code == 503
        assert (await client.post("/api/chat/general-analysis-stream", headers=headers)).status_code == 200
    first, retry = queue.get_nowait(), queue.get_nowait()
    assert first["turn_id"] == retry["turn_id"]
    assert first["usage_failed"] is True and retry["usage_failed"] is False
    async with pool.acquire() as connection:
        await llm_metrics.write_usage_batch(connection, [first])
        await llm_metrics.write_usage_batch(connection, [retry, first, retry])
    rows = await root.fetch(
        """SELECT attempt_id, usage_failed, cache_hit, status_code, actual_level, level_reason
           FROM smart_bi_llm_usage WHERE turn_id=$1""", first["turn_id"],
    )
    assert [tuple(row) for row in rows] == [(first["turn_id"], False, True, 200, "basic", "invalid_level")]
