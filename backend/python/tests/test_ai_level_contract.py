"""AI level routing through signed requests, shared egress and real cache keys."""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
from uuid import UUID, uuid4

from fastapi import FastAPI
from fastapi.responses import StreamingResponse
from httpx import ASGITransport, AsyncClient, MockTransport, Response
import jwt
import pytest

from auth_middleware import JWTAuthMiddleware
from common import factory_secrecy, llm_client, llm_metrics, llm_router
from common.ai_level_context import LevelTurn, current_level_turn, level_evidence
from common.llm_cache import cache_key
from common.smartbi_analysis_cache import AnalysisScope, result_key
from smartbi.services import ai_levels
from tests.analysis_cache_fixtures import analysis_cache  # noqa: F401

SECRET = "ai-level-fixture-signing-secret-longer-than-32"
FACTORY = "LEVEL_TEST_1"
OTHER = "LEVEL_TEST_2"
LOW = {"version": "v1", "location": "fixture-local", "decision": [["test", "decision-v1"]],
       "generation": [["test", "generation-v1"]]}
HIGH = {"version": "v1", "location": "fixture-cloud", "decision": [["test", "decision-v2"]],
        "generation": [["test", "generation-v2"]]}
REQUEST = {"messages": [{"role": "user", "content": "测试问题"}]}


def catalog():
    return ai_levels.Catalog.model_validate({"levels": [
        {"id": "basic", "customer_name": "基础", "status": "on", "order": 1,
         "scenes": {scene: LOW for scene in ai_levels.SCENES}},
        {"id": "standard", "customer_name": "标准", "status": "on", "order": 2,
         "scenes": {scene: HIGH for scene in ai_levels.SCENES}},
        {"id": "advanced", "customer_name": "高级", "status": "shadow", "order": 3,
         "scenes": {scene: HIGH for scene in ai_levels.SCENES}},
    ]})


def auth_headers(factory=FACTORY, role="operator", **headers):
    claims = {"factoryId": factory, "role": role, "userId": 19, "sub": "ai-level-test",
              "exp": datetime.now(timezone.utc) + timedelta(minutes=3)}
    if factory == "PLATFORM":
        claims["actorType"] = "PLATFORM_ADMIN"
    return {"Authorization": f"Bearer {jwt.encode(claims, SECRET, algorithm='HS256')}", **headers}


def app_with_auth():
    app = FastAPI()
    app.add_middleware(ai_levels.AILevelMiddleware)
    app.add_middleware(JWTAuthMiddleware, jwt_secret=SECRET, enabled=True)
    return app


def policy(ceiling="standard"):
    return ai_levels.FactoryPolicy(default_level="basic", max_level=ceiling)


@contextmanager
def enrolled(level="basic", scene="upload", *, protected=False, version=None):
    chosen = catalog().levels[0 if level == "basic" else 1]
    route = chosen.scenes[scene]
    if version:
        route = route.model_copy(update={"version": version})
    turn = LevelTurn(uuid4(), FACTORY, scene, level, level, "legacy" if protected else level,
                     "secrecy" if protected else "requested", None if protected else route.runtime(),
                     protected=protected)
    token = current_level_turn.set(turn)
    try:
        yield turn
    finally:
        current_level_turn.reset(token)


@pytest.fixture
def upstream(monkeypatch):
    sent = []

    async def handle(request):
        sent.append(request.content)
        payload = json.loads(request.content)
        if payload["model"] == "invalid-output":
            return Response(200, json={"choices": [{"message": {"content": ""}}],
                                       "usage": {"prompt_tokens": 3, "total_tokens": 3}})
        if payload["model"] == "upstream-error":
            return Response(200, json={"error": {"code": "fixture-error"}, "usage": {"total_tokens": 2}})
        if payload.get("stream"):
            events = [
                {"choices": [{"delta": {"content": "ready"}, "finish_reason": "stop"}]},
                {"choices": [], "usage": {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12}},
            ]
            return Response(200, text="".join(f"data: {json.dumps(event)}\n\n" for event in events) + "data: [DONE]\n\n")
        return Response(200, json={"choices": [{"message": {"content": "ready"}}],
                                   "usage": {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12}})

    async def names():
        return []

    raw = AsyncClient(transport=MockTransport(handle), event_hooks={"response": [llm_metrics.metrics_response_hook]})
    client = llm_client._RedactingLLMClient(raw)
    monkeypatch.setattr(llm_router, "_client_for", lambda _: client)
    monkeypatch.setattr(llm_router, "get_llm_http_client", lambda: client)
    monkeypatch.setattr(llm_router, "_refuse_reason", lambda *_: None)
    monkeypatch.setattr(llm_router, "_cb_should_skip", lambda *_: False)
    monkeypatch.setattr(llm_router, "_quota_should_skip", lambda *_: False)
    monkeypatch.setattr(llm_router, "_quota_record_success", lambda *_: None)
    monkeypatch.setattr(llm_router, "_provider_config", lambda _: ("https://fixture.invalid/v1", "fixture"))
    monkeypatch.setitem(llm_router.SLOT_MODELS, llm_router.SLOT.CHAT, [("test", "legacy-model")])
    monkeypatch.setattr(llm_client, "_protected_names_for_egress", names)
    return sent


async def stream_text(slot=llm_router.SLOT.CHAT):
    return "".join([event["text"] async for event in _stream_deltas(slot)])


async def _stream_deltas(slot):
    async for event in llm_router.call_chain_stream(slot, REQUEST):
        if event["type"] == "delta":
            yield event


@pytest.mark.asyncio
async def test_unconfigured_wire_and_cache_snapshot(monkeypatch, upstream):
    async def no_assignment(_):
        return None

    monkeypatch.setattr(ai_levels, "load_factory_catalog", no_assignment)
    app = app_with_auth()

    @app.post("/api/chat/general-analysis")
    async def answer():
        assert current_level_turn.get() is None
        return await llm_router.call_chain(llm_router.SLOT.CHAT, REQUEST)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://app") as client:
        response = await client.post("/api/chat/general-analysis", headers=auth_headers(**{"X-AI-Level": "advanced"}))
    assert response.status_code == 200
    assert upstream == ['{"messages":[{"role":"user","content":"测试问题"}],"model":"legacy-model"}'.encode()]
    assert cache_key("fixture", "chat") == "a32f947df325aa94f226b02a74d739ab"


def test_invalid_request_defaults_and_ceiling_wins():
    cfg = catalog()
    for requested in ("missing", "!invalid", "advanced"):
        chosen, actual, reason, route = ai_levels.resolve_level(cfg, policy(), "chart", requested, protected=False)
        assert (chosen, actual, reason) == ("basic", "basic", "invalid_level")
        assert route.generation == (("test", "generation-v1"),)
    assert ai_levels.resolve_level(cfg, policy("advanced"), "chart", "advanced", protected=False)[:3] == (
        "advanced", "legacy", "shadow")


@pytest.mark.asyncio
async def test_secrecy_unavailable_disables_selected_chain_and_forces_full_redaction(monkeypatch):
    async def unreadable(_):
        raise RuntimeError("policy offline")

    monkeypatch.setattr(factory_secrecy, "_read", unreadable)
    protected = await ai_levels.secrecy_required(FACTORY)
    selected, actual, reason, route = ai_levels.resolve_level(catalog(), policy(), "upload", "standard",
                                                             protected=protected)
    assert (selected, actual, reason, route) == ("standard", "legacy", "secrecy", None)
    with enrolled(protected=True):
        assert await llm_client._egress_redaction_on(FACTORY) is True


@pytest.mark.asyncio
async def test_catalog_outage_protects_legacy_transport(monkeypatch):
    async def broken_catalog(_):
        raise RuntimeError("catalog offline")

    monkeypatch.setattr(ai_levels, "load_factory_catalog", broken_catalog)
    app = app_with_auth()

    @app.post("/api/chat/general-analysis")
    async def answer():
        turn = current_level_turn.get()
        assert turn is not None and turn.protected
        assert await llm_client._egress_redaction_on(FACTORY)
        return turn.evidence()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://app") as client:
        response = await client.post("/api/chat/general-analysis", headers=auth_headers(**{"X-AI-Level": "advanced"}))
    assert response.json()["reason"] == "config_unavailable"


def test_cache_namespaces_use_actual_level_and_chain_version():
    scope = AnalysisScope(FACTORY, "operator")

    def keys():
        from smartbi.services.distillation_capture import compute_input_hash
        return (
            result_key(scope, "chart-insight", ["fixture"], prompt_version="p", model_version="m").field,
            cache_key("fixture", "chat"),
            compute_input_hash("fixture"),
        )

    legacy = keys()
    with enrolled("basic"):
        basic = keys()
    with enrolled("standard"):
        standard = keys()
    with enrolled("basic", version="v2"):
        changed = keys()
    with enrolled("standard", protected=True):
        protected = keys()
    assert all(len(set(values)) == 5 for values in zip(legacy, basic, standard, changed, protected))


@pytest.mark.asyncio
async def test_configured_both_transports_route_and_meter_real_attempts(monkeypatch, upstream):
    import asyncio
    queue = asyncio.Queue()
    monkeypatch.setattr(llm_metrics, "_enabled", True)
    monkeypatch.setattr(llm_metrics, "_usage_queue", queue)
    with enrolled("standard") as turn:
        await llm_router.call_chain(llm_router.SLOT.CHAT, REQUEST)
        assert await stream_text() == "ready"
    assert [json.loads(payload)["model"] for payload in upstream] == ["generation-v2"] * 2
    attempts = [queue.get_nowait(), queue.get_nowait()]
    assert queue.empty()
    assert {r["turn_id"] for r in attempts} == {turn.id}
    assert len({r["attempt_id"] for r in attempts}) == 2
    assert all((r["actual_level"], r["total_tokens"], r["usage_failed"]) == ("standard", 12, False)
               for r in attempts)


@pytest.mark.asyncio
async def test_paid_provider_gate_in_configured_chain(monkeypatch, upstream):
    monkeypatch.delenv("LLM_PAID_GENERATIVE", raising=False)
    with enrolled() as turn:
        from common.ai_level_context import LevelRoute
        turn.route = LevelRoute("fixture", "fixture", (("test", "decision"),), (("openai", "refused"),))
        with pytest.raises(llm_router.LLMChainExhausted, match="paid_generative_disabled"):
            await llm_router.call_chain(llm_router.SLOT.CHAT, REQUEST)
    assert upstream == []


@pytest.mark.asyncio
async def test_model_rejections_keep_cost_and_record_failed_attempts(monkeypatch, upstream):
    import asyncio
    from common.ai_level_context import LevelRoute

    queue = asyncio.Queue()
    monkeypatch.setattr(llm_metrics, "_enabled", True)
    monkeypatch.setattr(llm_metrics, "_usage_queue", queue)
    with enrolled() as turn:
        turn.route = LevelRoute("fixture", "fixture", (("test", "decision"),),
                                (("test", "invalid-output"), ("test", "upstream-error"), ("test", "accepted")))
        await llm_router.call_chain(llm_router.SLOT.CHAT, REQUEST)
    assert len(upstream) == 3
    records = [queue.get_nowait() for _ in upstream]
    assert [(r["model"], r["usage_failed"], r["total_tokens"]) for r in records] == [
        ("invalid-output", True, 3), ("upstream-error", True, 2), ("accepted", False, 12),
    ]


@pytest.mark.parametrize(("body", "failed"), [
    (b'event: done\ndata: {"success":false}\n\n', True),
    (b'event: final\ndata: {"success": false}\n\n', True),
    (b'event: done\ndata: {"success":true,"incomplete":true}\n\n', True),
    (b'event: error\ndata: {}\n\n', True),
    (b'event: done\ndata: {"success":true}\n\n', False),
])
def test_stream_protocol_failure(body, failed):
    assert ai_levels.failed_event(body) is failed


@pytest.mark.asyncio
async def test_signed_identity_stream_and_post_share_turn_id(monkeypatch):
    import asyncio
    queue = asyncio.Queue()
    monkeypatch.setattr(llm_metrics, "_enabled", True)
    monkeypatch.setattr(llm_metrics, "_usage_queue", queue)

    async def config_for(factory):
        assert factory == FACTORY
        return ai_levels.FactoryCatalog(catalog(), policy())

    async def public_policy(_):
        return {}

    monkeypatch.setattr(ai_levels, "load_factory_catalog", config_for)
    monkeypatch.setattr(factory_secrecy, "_read", public_policy)
    app = app_with_auth()

    @app.post("/api/chat/general-analysis")
    async def post():
        return level_evidence()

    @app.post("/api/chat/general-analysis-stream")
    async def stream():
        async def events():
            from common.ai_level_context import note_cache_hit
            note_cache_hit()
            yield json.dumps(level_evidence())
        return StreamingResponse(events())

    supplied = str(uuid4())
    headers = auth_headers(**{"X-AI-Level": "advanced", "X-AI-Turn-Id": supplied, "X-Factory-Id": OTHER})
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://app") as client:
        post_response = await client.post("/api/chat/general-analysis", headers=headers)
        stream_response = await client.post("/api/chat/general-analysis-stream", headers=headers)
    assert post_response.json() == stream_response.json()
    assert post_response.json()["actualLevel"] == "basic"
    assert post_response.json()["reason"] == "invalid_level"
    normal, streamed = queue.get_nowait(), queue.get_nowait()
    assert normal["attempt_id"] == streamed["attempt_id"] == UUID(post_response.json()["turnId"])
    assert streamed["cache_hit"] is True
    assert current_level_turn.get() is None


@pytest.mark.asyncio
async def test_real_chart_entry_never_reuses_other_level_or_version(monkeypatch, analysis_cache):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from smartbi.api import chart_insight
    from smartbi.services.insights.chart_insight_service import ChartInsightService
    from tests.test_chart_insight_answer_cache import answer, model_result, payload

    cfg = catalog()

    async def config_for(factory):
        assert factory == FACTORY
        return ai_levels.FactoryCatalog(cfg, policy())

    monkeypatch.delenv("CHART_INSIGHT_DETERMINISTIC_FIRST", raising=False)
    monkeypatch.setattr(ai_levels, "load_factory_catalog", config_for)
    monkeypatch.setattr(factory_secrecy, "_read", AsyncMock(return_value={}))
    monkeypatch.setattr(chart_insight, "can_view_insight_prices", AsyncMock(return_value=True))
    service = ChartInsightService(pool=None, budget_tracker=SimpleNamespace(
        check_budget=AsyncMock(return_value=SimpleNamespace(blocked=False)), consume=AsyncMock(),
    ))
    model = AsyncMock(side_effect=model_result)
    monkeypatch.setattr(service, "_call_llm", model)
    monkeypatch.setattr(chart_insight, "_service", service)
    app = app_with_auth()
    app.include_router(chart_insight.router, prefix="/api/smartbi")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://app") as client:
        async def ask(level):
            response = await client.post("/api/smartbi/chart-insight", json=payload(factory_id=FACTORY),
                                         headers=auth_headers(**{"X-AI-Level": level}))
            return answer(response)

        basic = await ask("basic")
        standard = await ask("standard")
        assert not basic["cacheHit"] and not standard["cacheHit"]
        assert basic["cacheToken"] != standard["cacheToken"]
        assert (await ask("basic"))["cacheHit"] is True
        cfg.levels[0].scenes["chart"].version = "v2"
        assert (await ask("basic"))["cacheHit"] is False
    assert model.await_count == 3


@pytest.mark.asyncio
async def test_corpus_level_evidence_uses_existing_consent_and_keeps_separate_hashes(monkeypatch):
    from smartbi.services.distillation_capture import persist_distillation_sample
    from tests.test_distillation_capture import _RecordingPool

    monkeypatch.setenv("SMARTBI_DISTILL_CAPTURE", "1")
    sink = []
    args = dict(source="chat_qa", task_type="qa", input_text="件数 27", teacher_output="数量为 27",
                factory_id=FACTORY)
    for level in ("basic", "standard", "basic"):
        with enrolled(level) as turn:
            await persist_distillation_sample(_RecordingPool(sink), **args)
            if sink:
                assert json.loads(sink[-1][1][-1])["aiLevel"] == turn.evidence()
    assert len(sink) == 3
    assert len({params[9] for _, params in sink}) == 3
    assert all("27" not in params[6] and "27" not in params[8] for _, params in sink)
    with enrolled():
        await persist_distillation_sample(_RecordingPool(sink, consent={FACTORY: "withdrawn"}), **args)
    assert len(sink) == 3


@pytest.mark.asyncio
async def test_decision_entry_flywheel_trace_and_usage_share_turn(monkeypatch):
    import asyncio
    from tests.test_intent_flywheel_decision_trace import _app

    queue = asyncio.Queue()
    monkeypatch.setattr(llm_metrics, "_enabled", True)
    monkeypatch.setattr(llm_metrics, "_usage_queue", queue)
    monkeypatch.setenv("INTERNAL_API_SECRET", SECRET)

    async def assignment(factory):
        assert factory == "F006"
        return ai_levels.FactoryCatalog(catalog(), policy())

    async def public_policy(_):
        return {}

    monkeypatch.setattr(ai_levels, "load_factory_catalog", assignment)
    monkeypatch.setattr(factory_secrecy, "_read", public_policy)
    app = _app(monkeypatch)
    app.add_middleware(ai_levels.AILevelMiddleware)
    app.add_middleware(JWTAuthMiddleware, jwt_secret=SECRET, enabled=True)
    headers = {"X-Internal-Secret": SECRET, "X-Factory-Id": "F006", "X-User-Id": "1686",
               "X-AI-Level": "standard", "X-AI-Turn-Id": str(uuid4())}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://app") as client:
        response = await client.post("/api/ai/intent/match", headers=headers, json={
            "query": "请查当前原料的可用库存", "factoryId": "F006", "businessType": "FACTORY",
            "userId": "1686", "role": "operator", "history": [],
        })
    assert response.status_code == 200 and response.json()["success"]
    trace = response.json()["data"]["decisionTrace"]
    assert trace["optionSetHash"].startswith("os-sha256:")
    assert trace["aiLevel"]["actualLevel"] == "standard"
    recorded = queue.get_nowait()
    assert recorded["turn_id"] == UUID(trace["aiLevel"]["turnId"])
    assert recorded["chain_version"] == trace["aiLevel"]["chainVersion"]
