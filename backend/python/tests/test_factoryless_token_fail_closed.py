"""A token without a factory is not "any factory" (SEC-C-1, B243).

Drives the real JWTAuthMiddleware and the real routers: the 8 admin checks used to
read ``if jwt_factory and wanted != jwt_factory``, so a token whose factoryId claim
was missing skipped them; a 7-day refresh token also passed as an access token.
"""
from __future__ import annotations

import ast
import time
from pathlib import Path
from unittest.mock import AsyncMock

import jwt as pyjwt
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from auth_middleware import JWTAuthMiddleware
from smartbi.api import (
    data_quality_queue_admin,
    factory_etl_admin,
    factory_provenance_config,
    provenance_audit,
)

SECRET = "test-secret-only-for-factoryless-tokens"
INTERNAL = "test-internal-secret"
OWN, OTHER = "F_OWN", "F_OTHER"
QUEUE = "/api/smartbi/admin/data-quality-queue"
CONFIG = "/api/smartbi/factory-config/provenance"
AUDIT = "/api/smartbi/provenance/audit"
ETL = "/api/smartbi/factory/etl"


def _bearer(**claims):
    claims.setdefault("userId", 7)
    claims.setdefault("role", "factory_super_admin")
    claims.setdefault("exp", int(time.time()) + 3600)
    return {"Authorization": "Bearer " + pyjwt.encode(claims, SECRET, algorithm="HS256")}


ADMIN_OWN = _bearer(factoryId=OWN)
PLATFORM = _bearer(factoryId="PLATFORM", role="platform_admin")
NO_FACTORY = [
    pytest.param(_bearer(), id="claim-missing"),
    pytest.param(_bearer(factoryId=None), id="claim-null"),
    pytest.param(_bearer(factoryId="  "), id="claim-blank"),
    pytest.param(_bearer(role="permission_admin"), id="permission-admin"),
    pytest.param(_bearer(role="platform_admin"), id="platform-role-without-platform-factory"),
]


class _Ctx:
    def __init__(self, value):
        self.value = value

    async def __aenter__(self):
        return self.value

    async def __aexit__(self, *_a):
        return False


class _Conn:
    """Answers the history endpoint's two reads."""

    def transaction(self):
        return _Ctx(self)

    async def execute(self, *_a):
        return None

    async def fetchrow(self, *_a):
        return {"entity_type": "store", "raw_name": "x"}

    async def fetch(self, *_a):
        return []


class _Pool:
    def acquire(self):
        return _Ctx(_Conn())


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("INTERNAL_API_SECRET", INTERNAL)
    monkeypatch.setattr(factory_etl_admin, "_running_jobs", {})
    monkeypatch.setattr(factory_etl_admin, "_enqueue_job", AsyncMock())

    item = {"id": 1, "factoryId": OWN, "status": "PENDING", "entityType": "store", "submitter": None}
    monkeypatch.setattr(data_quality_queue_admin, "get_pg_pool", AsyncMock(return_value=_Pool()))
    monkeypatch.setattr(data_quality_queue_admin, "_get_queue_item", AsyncMock(return_value=item))
    monkeypatch.setattr(data_quality_queue_admin, "_fetch_queue_items", AsyncMock(return_value=([{"id": 1}], 1)))
    writes = AsyncMock(return_value={"id": 1, "raw_name": "x", "entity_type": "sheet_merge"})
    monkeypatch.setattr(data_quality_queue_admin, "_update_queue_resolved", writes)
    # A None pool answers 503: past the tenant check, before any SQL.
    monkeypatch.setattr(factory_provenance_config, "get_pg_pool", AsyncMock(return_value=None))
    audit_pool = AsyncMock(return_value=_Pool())
    monkeypatch.setattr(provenance_audit, "get_pg_pool", audit_pool)

    app = FastAPI()
    app.include_router(data_quality_queue_admin.router, prefix=QUEUE)
    app.include_router(factory_provenance_config.router, prefix="/api/smartbi/factory-config")
    app.include_router(provenance_audit.router, prefix="/api/smartbi/provenance")
    app.include_router(factory_etl_admin.router, prefix=ETL)
    app.add_middleware(JWTAuthMiddleware, jwt_secret=SECRET, enabled=True)
    with TestClient(app, raise_server_exceptions=False) as c:
        c.writes = writes
        c.audit_pool = audit_pool
        yield c


def _calls(client, headers, factory=OWN):
    """Every tenant-scoped call, asking for ``factory``."""
    resolve = {"action": "confirm", "resolvedToEntityId": 9}
    config = {"factoryId": factory, "diffThreshold": 0.3, "sourcePriorities": {}, "industryDefaults": {}}
    audit = {"factory_id": factory, "entity_type": "product", "entity_id": "1", "field": "price"}
    return {
        "list": client.get(f"{QUEUE}/list", params={"factoryId": factory}, headers=headers),
        "resolve": client.post(f"{QUEUE}/1/resolve", json=resolve, headers=headers),
        "reject": client.post(f"{QUEUE}/1/reject", json={"reason": "不对"}, headers=headers),
        "history": client.get(f"{QUEUE}/1/history", headers=headers),
        "config-get": client.get(CONFIG, params={"factory_id": factory}, headers=headers),
        "config-put": client.put(CONFIG, json=config, headers=headers),
        "audit": client.get(AUDIT, params=audit, headers=headers),
        "etl-trigger": client.post(f"{ETL}/trigger", json={"factoryId": factory}, headers=headers),
        "etl-status": client.get(f"{ETL}/status", params={"factoryId": factory}, headers=headers),
    }


def _batch(client, headers):
    return client.post(f"{QUEUE}/batch-resolve", headers=headers,
                       json={"ids": [1], "action": "confirm", "resolvedToEntityId": 9})


@pytest.mark.parametrize("headers", NO_FACTORY)
def test_token_without_a_factory_reaches_no_factory(client, headers):
    for name, response in _calls(client, headers).items():
        assert response.status_code == 403, (name, response.status_code, response.text)
        # refused by the tenant check, not by the role check
        assert "管理员权限" not in response.text, (name, response.text)
    assert client.writes.await_count == 0
    assert client.audit_pool.await_count == 0
    batch = _batch(client, headers)
    assert batch.status_code == 200 and batch.json()["successCount"] == 0
    assert "自己工厂" in batch.json()["failedItems"][0]["reason"]
    assert client.writes.await_count == 0


def test_other_factorys_admin_is_still_refused(client):
    for name, response in _calls(client, _bearer(factoryId=OTHER)).items():
        assert response.status_code == 403, (name, response.status_code)


def test_own_factory_admin_still_passes_every_check(client):
    got = _calls(client, ADMIN_OWN)
    assert got["list"].status_code == 200 and got["list"].json()["total"] == 1
    assert got["resolve"].status_code == 200
    assert got["history"].status_code == 200
    assert got["etl-trigger"].status_code == 200
    # past the tenant check: the database is what is missing here
    assert got["config-get"].status_code == got["config-put"].status_code == 503
    assert got["audit"].status_code != 403 and client.audit_pool.await_count == 1
    assert got["reject"].status_code != 403 and got["etl-status"].status_code != 403
    assert _batch(client, ADMIN_OWN).json()["successCount"] == 1


def test_platform_admin_still_works_across_factories(client):
    got = _calls(client, PLATFORM)
    assert got["list"].status_code == got["resolve"].status_code == got["history"].status_code == 200
    assert got["etl-trigger"].status_code == 200
    # provenance config / audit never allowed a platform token (factoryId != PLATFORM): unchanged
    assert got["config-get"].status_code == got["audit"].status_code == 403


@pytest.mark.parametrize("extra, status", [({}, 200), ({"X-Factory-Id": OWN}, 200), ({"X-Factory-Id": OTHER}, 403)])
def test_internal_java_calls_are_unchanged(client, extra, status):
    got = _calls(client, {"X-Internal-Secret": INTERNAL, **extra})
    assert got["list"].status_code == got["resolve"].status_code == got["history"].status_code == status
    assert got["config-get"].status_code == (503 if status == 200 else 403)
    assert got["etl-trigger"].status_code == 200  # ETL scope check exempts internal calls


def test_refresh_token_is_not_an_access_token(client):
    refresh = client.get(f"{QUEUE}/list", params={"factoryId": OWN}, headers=_bearer(factoryId=OWN, type="refresh"))
    assert refresh.status_code == 401 and refresh.json()["code"] == "TOKEN_INVALID"
    # identical claims without the marker are accepted: the marker is what was refused
    assert client.get(f"{QUEUE}/list", params={"factoryId": OWN}, headers=ADMIN_OWN).status_code == 200


def _skips_when_factory_missing(node: ast.AST) -> bool:
    """``x and y != x`` where x is a local naming the caller's factory."""
    if not (isinstance(node, ast.BoolOp) and isinstance(node.op, ast.And)):
        return False
    names = {v.id for v in node.values if isinstance(v, ast.Name)}
    callers = {n for n in names if "factory" in n and n.split("_")[0] in {"jwt", "token", "caller", "user", "auth"}}
    return any(
        isinstance(value, ast.Compare)
        and any(isinstance(op, ast.NotEq) for op in value.ops)
        and callers & {n.id for n in ast.walk(value) if isinstance(n, ast.Name)}
        for value in node.values
    )


def test_no_check_is_skipped_by_a_missing_caller_factory():
    probe = ast.parse("if role != 'platform_admin' and jwt_factory_id and wanted != jwt_factory_id:\n    pass")
    assert any(_skips_when_factory_missing(n) for n in ast.walk(probe))

    root = Path(__file__).resolve().parents[1]
    scanned, found = 0, []
    for path in sorted(root.rglob("*.py")):
        parts = path.relative_to(root).parts
        if "tests" in parts or path.name.startswith("test_") or any(p.startswith((".", "venv")) for p in parts):
            continue
        tree = ast.parse(path.read_text(encoding="utf-8-sig"))
        scanned += 1
        found += [f"{path.relative_to(root)}:{n.lineno}" for n in ast.walk(tree) if _skips_when_factory_missing(n)]
    assert scanned > 200
    assert found == []
