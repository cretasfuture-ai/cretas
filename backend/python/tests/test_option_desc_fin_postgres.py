"""Apply the exact forward and rollback SQL on a disposable PostgreSQL database."""
import json
import os
from pathlib import Path
from urllib.parse import urlsplit

import asyncpg
import pytest
import pytest_asyncio


ROOT = Path(__file__).resolve().parents[3]
DB = ROOT / "backend/java/cretas-api/src/main/resources/db"
KEY = "V20261124_01__option_desc_fin_intent_wording"
FORWARD = DB / "flyway" / f"{KEY}.sql"
ROLLBACK = DB / "manual-rollback" / f"{KEY}_rollback.sql"
LATEST_PREDECESSOR = DB / "flyway/V20261118_95__workdesk_wrong_answers_recognition.sql"
BASELINE = json.loads((ROOT / "scripts/ai/factory_catalog_v51_wording.json").read_text(encoding="utf-8"))
CATALOG = json.loads((DB.parent / "ai/factory-intent-catalog.json").read_text(encoding="utf-8"))
CURRENT = {row["intent_code"]: row for row in CATALOG["canonical_intents"]}
DSN = os.environ.get("SMARTBI_PG_DSN")
pytestmark = pytest.mark.skipif(not DSN, reason="requires disposable SMARTBI_PG_DSN PostgreSQL")


def text(row):
    return row["intent_name"], row["description"]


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
async def test_all_ten_and_no_other_columns_then_empty_on_rerun(pg):
    assert len(BASELINE) == 10
    for code in BASELINE:
        await seed(pg, code)
    # Exercise the deployed predecessor, which rewrote both pending-receipt
    # descriptions after the immutable V51 catalog snapshot.
    await pg.execute(LATEST_PREDECESSOR.read_text(encoding="utf-8"))
    before = await snapshot(pg)
    changed = await apply(pg)
    assert {code: row["id"] for code, row in changed.items()} == {code: code for code in BASELINE}
    assert await snapshot(pg) == {code: {
        **row, "intent_name": CURRENT[code]["intent_name"], "description": CURRENT[code]["description"]
    } for code, row in before.items()}
    assert await apply(pg) == {}
    await pg.execute("SELECT set_config('option_desc_fin.updated_rows', $1, true)", json.dumps(changed))
    await pg.execute(ROLLBACK.read_text(encoding="utf-8"))
    assert await snapshot(pg) == before


@pytest.mark.asyncio
async def test_manual_edits_and_scope_survive_forward_and_inverse(pg):
    codes = list(BASELINE)
    first, edited_after, manual_name, manual_desc, tenant, deleted, inactive, already = (
        code for code in codes if code not in {"MATERIAL_TODAY_RECEIVING_QUERY", "WAREHOUSE_TODAY_RECEIVING_PENDING"})
    await seed(pg, first)
    await seed(pg, edited_after)
    await seed(pg, manual_name, ("人工标题", BASELINE[manual_name]["description"]))
    await seed(pg, manual_desc, (BASELINE[manual_desc]["intent_name"], None))
    await seed(pg, tenant, factory_id="F006")
    await seed(pg, inactive, active=False)
    await seed(pg, deleted, deleted=True)
    await seed(pg, already, text(CURRENT[already]))
    await seed(pg, "UNRELATED", text(BASELINE[first]))
    before = await snapshot(pg)
    changed = await apply(pg)
    after = await snapshot(pg)
    for code in (manual_name, manual_desc):
        assert after[code] == before[code], f"manual wording overwritten: {code}"
    for code in (tenant, inactive, deleted, already, "UNRELATED"):
        assert after[code] == before[code], f"out-of-scope row overwritten: {code}"
    assert {code: row["id"] for code, row in changed.items()} == {first: first, edited_after: edited_after}
    await pg.execute("UPDATE ai_intent_configs SET description = '部署后人工编辑' WHERE id = $1", edited_after)
    await pg.execute("SELECT set_config('option_desc_fin.updated_rows', $1, true)", json.dumps(changed))
    await pg.execute(ROLLBACK.read_text(encoding="utf-8"))
    restored = await snapshot(pg)
    assert restored == {**before, edited_after: {**after[edited_after], "description": "部署后人工编辑"}}
    await pg.execute(ROLLBACK.read_text(encoding="utf-8"))
    assert await snapshot(pg) == restored


@pytest.mark.asyncio
async def test_legacy_income_statement_restores_its_exact_seed_text(pg):
    code = "INCOME_STATEMENT_QUERY"
    # V20260820_02__sprint8_p2_finance_intents.sql seeded the short version.
    await seed(pg, code, ("利润表", "生成 factory 期间内利润表 (4 层: 收入 → 成本 → 毛利 → 净利润). read-only."))
    before = await snapshot(pg)
    receipt = await apply(pg)
    assert text((await snapshot(pg))[code]) == text(CURRENT[code])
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
    code = next(iter(BASELINE))
    await seed(pg, code, text(CURRENT[code]))
    before = await snapshot(pg)
    with pytest.raises(asyncpg.RaiseError, match="rollback requires the migration JSON receipt"):
        async with pg.transaction():
            await pg.execute(ROLLBACK.read_text(encoding="utf-8"))
    assert await snapshot(pg) == before
