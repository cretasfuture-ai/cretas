"""Real intent HTTP route and HTTPX pools with a loopback-only Decisions supplier."""
import asyncio
import json
import os
import time
from collections import Counter
from contextlib import asynccontextmanager

import httpx
import pytest
from fastapi import FastAPI, Request
from prometheus_client import REGISTRY
from prometheus_fastapi_instrumentator import Instrumentator

from ai import api, legacy_exit_metrics, registry
from ai.config import AIConfig
from ai.db import IntentSnapshot
from ai.matcher.decision import LETTERS, DecisionMatcher, RequestPurpose
from ai.matcher.fallback_combo import ACTS
from ai.orchestrator import Orchestrator
from common import llm_client, llm_router

FACTORY = "F_LUNA_LOCAL"
ROWS = [
    {"id": "1", "intent_code": "ORDER_LIST", "intent_name": "订单列表", "description": "查订单",
     "intent_category": "SALES", "business_type": "FACTORY", "is_active": True, "sensitivity_level": "LOW"},
    {"id": "2", "intent_code": "ORDER_STATUS", "intent_name": "订单状态", "description": "查订单状态",
     "intent_category": "SALES", "business_type": "FACTORY", "is_active": True, "sensitivity_level": "LOW"},
]
BODY = {"query": "查订单列表", "factoryId": FACTORY, "businessType": "FACTORY",
        "role": "operator", "userId": "1", "askPolicy": "AGGRESSIVE"}
OLD_BUDGET_SECONDS = 0.6


class Matcher(DecisionMatcher):
    async def shortlist(self, query, role, visible, history=None):
        return [row["intent_code"] for row in ROWS]

    async def request_purpose(self, query, role, history=None):
        return RequestPurpose.CURRENT

    async def choose_qwen(self, query, role, options, history=None, special_options=False):
        return {"ORDER_STATUS": 0.98, "ORDER_LIST": 0.02}

    async def _call(self, payload, body_validator=None, content_validator=None):
        assert "这句话在对话中是什么动作" in payload["messages"][1]["content"]
        top = [{"token": LETTERS[ACTS.index("NEW_TASK")], "logprob": 0.0}]
        return {"choices": [{"logprobs": {"content": [{"top_logprobs": top}]}}]}


class Empty:
    async def match(self, *args, **kwargs):
        return []


class FakeSupplier:
    def __init__(self):
        self.mode = {"choice": "ok", "predicate": "ok"}
        self.calls = Counter()
        self.connections = {"choice": set(), "predicate": set()}
        self.handlers = set()
        self.sequence = 0
        self.arrived = asyncio.Event()
        self.release = asyncio.Event()

    async def serve(self, reader, writer):
        self.sequence += 1
        connection = self.sequence
        task = asyncio.current_task()
        self.handlers.add(task)
        try:
            while wire := await reader.readline():
                method, target, _ = wire.decode("ascii").split()
                assert method == "POST" and target.startswith("http://127.0.0.1:") and target.endswith("/decisions")
                headers = {}
                while (line := await reader.readline()) != b"\r\n":
                    name, value = line.decode("ascii").split(":", 1)
                    headers[name.lower()] = value.strip()
                assert headers["authorization"] == "Bearer loopback-test"
                body = json.loads(await reader.readexactly(int(headers["content-length"])))
                question = body["questions"][0]
                lane = question["type"]
                self.calls[lane] += 1
                self.connections[lane].add(connection)
                self.arrived.set()
                mode = self.mode[lane]
                if mode == "drop":
                    return
                if mode == "slow":
                    await asyncio.sleep(OLD_BUDGET_SECONDS * 3)
                elif mode == "hold":
                    await self.release.wait()
                elif mode == "warm":
                    await asyncio.sleep(0.04)
                if mode == "429":
                    raw, status = b'{"error":{"code":"rate_limit_exceeded"}}', "429 Too Many Requests"
                else:
                    answer = {"type": lane, "name": question["name"]}
                    if lane == "choice":
                        answer["probabilities"] = [
                            {"value": row["value"], "probability": 0.95 if row["description"].startswith(
                                "ORDER_LIST") else 0.0} for row in question["choices"]
                        ]
                    else:
                        answer["probability"] = 0.05
                    raw, status = json.dumps({"answers": [answer]}).encode(), "200 OK"
                writer.write(f"HTTP/1.1 {status}\r\nContent-Length: {len(raw)}\r\n\r\n".encode() + raw)
                await writer.drain()
        except (ConnectionError, asyncio.IncompleteReadError, asyncio.CancelledError):
            pass
        finally:
            self.handlers.discard(task)
            writer.close()
            try:
                await writer.wait_closed()
            except ConnectionError:
                pass


@pytest.fixture
def local_only(monkeypatch, egress_as_factory_request):
    registry.set_registry(registry.RegistrySnapshot())
    monkeypatch.setattr(api, "get_current_snapshot", lambda: IntentSnapshot(rows=ROWS))
    monkeypatch.setenv("LLM_OPENAI_API_KEY", "loopback-test")
    monkeypatch.setenv("LLM_EGRESS_FORCE", "primary")
    monkeypatch.setattr(llm_router, "_log_cache_and_record_budget", lambda *args, **kwargs: None)
    monkeypatch.setattr(llm_router, "aliyun_decision_enabled", lambda: False)
    for state in (llm_router._CB_FAILURES, llm_router._CB_LAST_FAIL, llm_router._QUOTA_EXHAUSTED_UNTIL):
        monkeypatch.delitem(state, "openai/gpt-6-luna", raising=False)
    yield
    registry.set_registry(registry.RegistrySnapshot())


@asynccontextmanager
async def routes(monkeypatch, luna_policy="factory"):
    supplier = FakeSupplier()
    server = await asyncio.start_server(supplier.serve, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    monkeypatch.setenv("LLM_EGRESS_PROXY", f"http://127.0.0.1:{port}")
    monkeypatch.setenv("LLM_OPENAI_BASE_URL", f"http://127.0.0.1:{port}/v1")
    app = FastAPI()
    app.include_router(api.router)
    Instrumentator().expose(app, endpoint="/metrics")
    app.state.ai_orchestrator = Orchestrator(
        semantic_matcher=Empty(), classifier_matcher=Empty(), llm_matcher=Empty(),
        candidate_retriever=Empty(), decision_matcher=Matcher(timeout_s=OLD_BUDGET_SECONDS * 2),
        config=AIConfig(decision_business_types="FACTORY", decision_special_options=True,
                        decision_fallback="combo", decision_luna_policy=luna_policy))

    @app.middleware("http")
    async def local_auth(request: Request, call_next):
        request.state.auth_method = "internal"
        request.state.factory_id = FACTORY
        return await call_next(request)

    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://local") as client:
            yield supplier, client
    finally:
        await llm_client.close_llm_client()
        server.close()
        await server.wait_closed()
        tasks = tuple(supplier.handlers)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def match(client):
    start = time.perf_counter()
    response = await client.post("/api/ai/intent/match", json=BODY)
    result = response.json()
    assert response.status_code == 200 and result["success"], result
    data = result["data"]
    return data["bestMatch"]["intentCode"], time.perf_counter() - start


def outcome(lane, reason):
    labels = {"slot": f"decision_{lane}", "outcome": reason, "worker": str(os.getpid())}
    return REGISTRY.get_sample_value("llm_decision_requests_total", labels) or 0


def p95(samples):
    return sorted(samples)[(95 * len(samples) + 99) // 100 - 1]


@pytest.mark.usefixtures("local_only")
def test_choices_have_their_own_pool_and_predicate_saturation_does_not_block_them(monkeypatch):
    async def run():
        async with routes(monkeypatch) as (supplier, client):
            supplier.mode["predicate"] = "hold"
            first = [asyncio.create_task(match(client)) for _ in range(8)]
            try:
                await asyncio.wait_for(supplier.arrived.wait(), 1)
                results = await asyncio.gather(*(match(client) for _ in range(5)))
                assert all(code == "ORDER_LIST" for code, _ in results)
                assert supplier.calls["predicate"] == 4
            finally:
                supplier.release.set()
                await asyncio.gather(*first)
            assert (await match(client))[0] == "ORDER_LIST"
            assert supplier.connections["choice"].isdisjoint(supplier.connections["predicate"])

    asyncio.run(run())


@pytest.mark.usefixtures("local_only")
def test_fifty_slow_requests_fall_back_with_capped_admission_and_no_retry(monkeypatch):
    async def run():
        async with routes(monkeypatch) as (supplier, client):
            # Time steady-state handling rather than one-time SSL context construction.
            assert (await match(client))[0] == "ORDER_LIST"
            supplier.calls.clear()
            supplier.mode = dict.fromkeys(supplier.mode, "slow")
            baseline = {reason: outcome("choice", reason) for reason in ("timeout", "busy")}
            results = await asyncio.gather(*(match(client) for _ in range(50)))
            latency = p95([elapsed for _, elapsed in results])
            print(f"burst p95={latency:.4f}s wire_calls={dict(supplier.calls)}")
            assert all(code == "ORDER_STATUS" for code, _ in results)
            assert latency < OLD_BUDGET_SECONDS + 0.4
            assert 1 <= supplier.calls["choice"] <= 16
            assert 1 <= supplier.calls["predicate"] <= 4
            assert outcome("choice", "busy") - baseline["busy"] == 50 - supplier.calls["choice"]
            assert outcome("choice", "timeout") - baseline["timeout"] == supplier.calls["choice"]

    asyncio.run(run())


@pytest.mark.usefixtures("local_only")
def test_disconnect_and_429_open_then_only_one_probe_restores_primary(monkeypatch):
    async def run():
        async with routes(monkeypatch, luna_policy="v1") as (supplier, client):
            for mode in ("drop", "429"):
                supplier.mode["choice"] = mode
                assert (await match(client))[0] == "ORDER_STATUS"
            assert supplier.calls["choice"] == 2
            assert (await match(client))[0] == "ORDER_STATUS"
            assert supplier.calls["choice"] == 2
            circuit_open_since = time.perf_counter()
            await asyncio.sleep(0.35)
            healthy_at = time.perf_counter()
            supplier.mode["choice"] = "hold"
            supplier.arrived.clear()
            await asyncio.sleep(max(0, circuit_open_since + 5.0 - time.perf_counter()))
            cancelled_probe = asyncio.create_task(match(client))
            try:
                await asyncio.wait_for(supplier.arrived.wait(), 0.8)
            finally:
                cancelled_probe.cancel()
                await asyncio.gather(cancelled_probe, return_exceptions=True)
            supplier.arrived.clear()
            wave = [asyncio.create_task(match(client)) for _ in range(15)]
            try:
                await asyncio.wait_for(supplier.arrived.wait(), 0.8)
                await asyncio.wait(wave, timeout=0.07)
                assert supplier.calls["choice"] == 4
            finally:
                supplier.release.set()
                results = await asyncio.gather(*wave)
            assert sum(code == "ORDER_LIST" for code, _ in results) == 1
            assert (await match(client))[0] == "ORDER_LIST"
            recovery = time.perf_counter() - healthy_at
            print(f"half-open positive latency={recovery:.3f}s, cooldown=5.0s")
            assert recovery <= 5.0

    asyncio.run(run())


@pytest.mark.usefixtures("local_only")
def test_circuit_is_scoped_to_endpoint_and_missing_configuration_is_counted(monkeypatch, caplog):
    async def run():
        async with routes(monkeypatch) as (supplier, client):
            supplier.mode = dict.fromkeys(supplier.mode, "429")
            alarm = legacy_exit_metrics.LUNA_ALARM
            monkeypatch.setattr(alarm, "min_samples", 2)
            alarm._reset(time.time())
            for _ in range(2):
                assert (await match(client))[0] == "ORDER_STATUS"
            assert "INTENT_LEGACY_EXIT_ALERT" in caplog.text and "luna_to_qwen_fallback" in caplog.text
            before_open = outcome("choice", "cb_open")
            assert (await match(client))[0] == "ORDER_STATUS"
            assert outcome("choice", "cb_open") == before_open + 1
            for mode in supplier.mode:
                supplier.mode[mode] = "ok"
            monkeypatch.setenv("LLM_OPENAI_BASE_URL", os.environ["LLM_OPENAI_BASE_URL"] + "/other")
            before_success = outcome("choice", "success")
            assert (await match(client))[0] == "ORDER_LIST"
            assert outcome("choice", "success") == before_success + 1
            before_unset = outcome("choice", "not_configured")
            calls = supplier.calls.copy()
            monkeypatch.delenv("LLM_OPENAI_API_KEY")
            assert (await match(client))[0] == "ORDER_STATUS"
            assert outcome("choice", "not_configured") == before_unset + 1
            assert supplier.calls == calls
            metrics = await client.get("/metrics")
            assert metrics.status_code == 200
            for result in ("success", "not_configured", "cb_open"):
                labels = f'outcome="{result}",slot="decision_choice",worker="{os.getpid()}"'
                assert f"llm_decision_requests_total{{{labels}}}" in metrics.text

    asyncio.run(run())


@pytest.mark.usefixtures("local_only")
def test_success_from_before_open_does_not_close_circuit(monkeypatch):
    async def run():
        async with routes(monkeypatch, luna_policy="v1") as (supplier, client):
            supplier.mode["choice"] = "hold"
            late = asyncio.create_task(match(client))
            try:
                await asyncio.wait_for(supplier.arrived.wait(), 0.8)
                supplier.mode["choice"] = "429"
                for _ in range(2):
                    assert (await match(client))[0] == "ORDER_STATUS"
            finally:
                supplier.release.set()
                assert (await late)[0] == "ORDER_LIST"
            supplier.mode["choice"] = "ok"
            assert (await match(client))[0] == "ORDER_STATUS"
            assert supplier.calls["choice"] == 3

    asyncio.run(run())


@pytest.mark.usefixtures("local_only")
def test_httpx_pool_timeout_has_short_wait_and_does_not_trip_circuit(monkeypatch):
    from common.llm_decision_guard import DECISIONS_MAX_INFLIGHT

    async def run():
        async with routes(monkeypatch, luna_policy="v1") as (supplier, client):
            # Shrink just the actual HTTPX pool to exercise backpressure independently of admission.
            with monkeypatch.context() as pool_limit:
                pool_limit.setitem(DECISIONS_MAX_INFLIGHT, "decision_choice", 1)
                llm_client.get_decision_http_client("decision_choice", os.environ["LLM_EGRESS_PROXY"])
            supplier.mode["choice"] = "hold"
            first = asyncio.create_task(match(client))
            try:
                await asyncio.wait_for(supplier.arrived.wait(), 0.8)
                baseline = outcome("choice", "pool_timeout")
                results = await asyncio.gather(match(client), match(client))
                assert all(code == "ORDER_STATUS" and elapsed < 0.35 for code, elapsed in results)
                assert outcome("choice", "pool_timeout") == baseline + 2
                assert supplier.calls["choice"] == 1
            finally:
                supplier.release.set()
                await first
            assert (await match(client))[0] == "ORDER_LIST"
            assert supplier.calls["choice"] == 2

    asyncio.run(run())


@pytest.mark.usefixtures("local_only")
def test_warm_primary_latency_sample(monkeypatch):
    async def run():
        async with routes(monkeypatch) as (supplier, client):
            supplier.mode = dict.fromkeys(supplier.mode, "warm")
            assert (await match(client))[0] == "ORDER_LIST"
            results = [await match(client) for _ in range(30)]
            latency = p95([elapsed for _, elapsed in results])
            print(f"warm p95={latency:.4f}s n={len(results)} provider_delay=0.04s")
            assert all(code == "ORDER_LIST" for code, _ in results)
            assert latency < OLD_BUDGET_SECONDS

    asyncio.run(run())
