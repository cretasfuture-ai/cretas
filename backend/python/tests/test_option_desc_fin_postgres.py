"""Exercise the rejected candidate's atomic migration on disposable PostgreSQL."""
import json
import hashlib
import os
from pathlib import Path
from urllib.parse import urlsplit

import asyncpg
import pytest
import pytest_asyncio


ROOT = Path(__file__).resolve().parents[3]
DB = ROOT / "backend/java/cretas-api/src/main/resources/db"
FIXTURES = Path(__file__).with_name("fixtures") / "option_desc_fin"
FORWARD = FIXTURES / "forward.sql"
ROLLBACK = FIXTURES / "rollback.sql"
V51 = DB / "flyway/V20261104_51__factory_intent_catalog_retirement.sql"
V51_BYTES = V51.read_bytes()
assert hashlib.sha256(V51_BYTES).hexdigest() == "3e90eeafba3644fef319962a6cd3f83dd3d2fe01477e57919e4a99cc735b3d9f"
HISTORICAL = {row["intent_code"]: row for row in
              json.loads(V51_BYTES.decode("utf-8").split("$factory_catalog$", 2)[1])["canonical_intents"]}
CODES = ("INCOME_STATEMENT_QUERY", "REPORT_DASHBOARD_OVERVIEW")
BASELINE = {code: HISTORICAL[code] for code in CODES}
CANDIDATE_SHA256 = {
    "INCOME_STATEMENT_QUERY": "f17a66ac8d853d9500ecc97623e7a8f0021804fb120f8653d7ddc9c403a9fc2a",
    "REPORT_DASHBOARD_OVERVIEW": "942e1db687414e2e41fa9ba6cb30d237330f37a741b6b131666c4f277ab629e7",
}
DSN = os.environ.get("SMARTBI_PG_DSN")
pytestmark = pytest.mark.skipif(not DSN, reason="requires disposable SMARTBI_PG_DSN PostgreSQL")


def text(row):
    return row["intent_name"], row["description"]


def wording_hash(row):
    return hashlib.sha256(json.dumps(text(row), ensure_ascii=False).encode()).hexdigest()


@pytest_asyncio.fixture
async def pg():
    assert urlsplit(DSN).hostname in ("localhost", "127.0.0.1", "::1")
    conn = await asyncpg.connect(DSN)
    try:
        tx = conn.transaction()
        await tx.start()
        try:
            await conn.execute("""CREATE TEMP TABLE ai_intent_configs (
                id varchar(50) PRIMARY KEY, intent_code varchar(50) NOT NULL UNIQUE,
                factory_id varchar(50), is_active boolean DEFAULT true, deleted_at timestamp,
                intent_name varchar(100) NOT NULL, description varchar(500), keywords jsonb DEFAULT '["unchanged"]',
                updated_at timestamp
            ) ON COMMIT DROP""")
            yield conn
        finally:
            await tx.rollback()
    finally:
        await conn.close()


async def seed(pg, code, wording=None, **overrides):
    args = {"id": code, "factory_id": None, "active": True, "deleted": False, **overrides}
    await pg.execute("""INSERT INTO ai_intent_configs
        (id, intent_code, intent_name, description, factory_id, is_active, deleted_at)
        VALUES ($1, $2, $3, $4, $5, $6, CASE WHEN $7 THEN CURRENT_TIMESTAMP END)""",
        args["id"], code, *(wording or text(BASELINE[code])), args["factory_id"], args["active"], args["deleted"])


async def snapshot(pg):
    return {row["intent_code"]: dict(row) for row in await pg.fetch("SELECT * FROM ai_intent_configs")}


async def apply(pg):
    notices = []

    def on_notice(_, message):
        if message.message.startswith("OPTION_DESC_FIN_UPDATED "):
            assert message.sqlstate == "01000"
            body = message.message.removeprefix("OPTION_DESC_FIN_UPDATED ")
            notices.append(json.loads(body.split(" (rows ")[0]))

    pg.add_log_listener(on_notice)
    try:
        await pg.execute(FORWARD.read_text(encoding="utf-8"))
    finally:
        pg.remove_log_listener(on_notice)
    [updated] = notices
    return updated


@pytest.mark.asyncio
async def test_entire_old_batch_and_no_other_columns_then_empty_on_rerun(pg):
    for code in BASELINE:
        await seed(pg, code)
    await seed(pg, "UNRELATED", text(HISTORICAL[CODES[0]]))
    before = await snapshot(pg)
    changed = await apply(pg)
    assert {code: row["id"] for code, row in changed.items()} == {code: code for code in BASELINE}
    after = await snapshot(pg)
    assert {code: wording_hash(after[code]) for code in CODES} == CANDIDATE_SHA256
    assert {code: ({**row, **dict(zip(("intent_name", "description"), text(before[code])))}
                   if code in BASELINE else row) for code, row in after.items()} == before
    assert await apply(pg) == {}
    await pg.execute("SELECT set_config('option_desc_fin.updated_rows', $1, true)", json.dumps(changed))
    await pg.execute(ROLLBACK.read_text(encoding="utf-8"))
    assert await snapshot(pg) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("difference", ["name", "description", "missing", "mixed", "tenant", "inactive", "deleted"])
async def test_invalid_batch_refuses_every_update(pg, difference):
    first, other = CODES
    await seed(pg, first)
    if difference != "missing":
        old_name, old_description = text(BASELINE[other])
        wording = {"name": ("人工名称", old_description), "description": (old_name, None)}.get(difference)
        await seed(pg, other, wording, **{"tenant": {"factory_id": "F006"}, "deleted": {"deleted": True},
                                         "inactive": {"active": False}}.get(difference, {}))
    if difference == "mixed":
        await apply(pg)
        await pg.execute("UPDATE ai_intent_configs SET intent_name = $1, description = $2 WHERE intent_code = $3",
                         *text(BASELINE[first]), first)
    before = await snapshot(pg)
    with pytest.raises(asyncpg.RaiseError, match="OPTION_DESC_FIN invalid batch"):
        async with pg.transaction():
            await apply(pg)
    assert await snapshot(pg) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["text", "id"])
async def test_inverse_preserves_later_changes(pg, change):
    first, edited_after = CODES
    await seed(pg, first)
    await seed(pg, edited_after)
    before = await snapshot(pg)
    changed = await apply(pg)
    await pg.execute({"text": "UPDATE ai_intent_configs SET description = '部署后人工编辑' WHERE id = $1",
                      "id": "UPDATE ai_intent_configs SET id = 'different-id' WHERE id = $1"}[change], edited_after)
    after = await snapshot(pg)
    await pg.execute("SELECT set_config('option_desc_fin.updated_rows', $1, true)", json.dumps(changed))
    await pg.execute(ROLLBACK.read_text(encoding="utf-8"))
    restored = await snapshot(pg)
    assert restored == {**before, edited_after: after[edited_after]}
    await pg.execute(ROLLBACK.read_text(encoding="utf-8"))
    assert await snapshot(pg) == restored


@pytest.mark.asyncio
async def test_legacy_income_statement_restores_its_exact_seed_text(pg):
    code = "INCOME_STATEMENT_QUERY"
    # V20260820_02__sprint8_p2_finance_intents.sql seeded the short version.
    await seed(pg, code, ("利润表", "生成 factory 期间内利润表 (4 层: 收入 → 成本 → 毛利 → 净利润). read-only."))
    await seed(pg, "REPORT_DASHBOARD_OVERVIEW")
    before = await snapshot(pg)
    receipt = await apply(pg)
    assert wording_hash((await snapshot(pg))[code]) == CANDIDATE_SHA256[code]
    await pg.execute("SELECT set_config('option_desc_fin.updated_rows', $1, true)", json.dumps(receipt))
    await pg.execute(ROLLBACK.read_text(encoding="utf-8"))
    assert await snapshot(pg) == before


@pytest.mark.asyncio
async def test_count_guard_rolls_back_partial_update(pg):
    first, second = list(BASELINE)[:2]
    await seed(pg, first)
    await seed(pg, second)
    before = await snapshot(pg)
    await pg.execute(f"""CREATE FUNCTION pg_temp.skip_one_wording() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN IF OLD.intent_code = '{second}' THEN RETURN NULL; END IF; RETURN NEW; END $$;
        CREATE TRIGGER skip_one_wording BEFORE UPDATE ON ai_intent_configs
        FOR EACH ROW EXECUTE FUNCTION pg_temp.skip_one_wording()""")
    with pytest.raises(asyncpg.RaiseError, match="row-count mismatch: expected 2, updated 1"):
        async with pg.transaction():
            await pg.execute(FORWARD.read_text(encoding="utf-8"))
    assert await snapshot(pg) == before


@pytest.mark.asyncio
async def test_rollback_requires_forward_receipt(pg):
    for code in CODES:
        await seed(pg, code)
    await apply(pg)
    before = await snapshot(pg)
    with pytest.raises(asyncpg.RaiseError, match="rollback requires the migration JSON receipt"):
        async with pg.transaction():
            await pg.execute(ROLLBACK.read_text(encoding="utf-8"))
    assert await snapshot(pg) == before
