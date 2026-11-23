"""Exercise the real intent HTTP route, with a local catalog and scripted model I/O."""
import json
import math
import re
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from ai import api, registry
from ai.config import AIConfig
from ai.db import IntentSnapshot
from ai.matcher.decision import DecisionMatcher
from ai.orchestrator import Orchestrator
from auth_middleware import JWTAuthMiddleware
from common import llm_router

FACTORY = "TEST-DIRECTION"
WRITE = "PURCHASE_ORDER_APPROVE"
READ = "PURCHASE_ORDER_LIST"
UNRELATED = "INVENTORY_QUERY"
WORK_COMPLETE = "WORK_PROCESS_TASK_COMPLETE"
DEMAND_QUERY = "PRODUCTION_DEMAND_QUERY"
DIAGNOSE_BATCH = "GATE_DIAGNOSE_BATCH"
USE_BATCH = "MATERIAL_BATCH_USE"
RECALL_ASSESSMENT = "FOOD_SAFETY_RECALL"


def _catalog_row(code, **metadata):
    return dict(id=code, config_version=1, intent_code=code, intent_name=code, is_active=True,
                business_type="FACTORY", factory_id=None, **metadata)


class EmptyRetriever:
    async def match(self, *args, **kwargs):
        return []


@pytest.fixture
async def recognize(monkeypatch, egress_as_factory_request):
    state = {"hop": 1, "act": "NEW_TASK", "calls": [], "shortlist": [WRITE, UNRELATED, READ],
             "scores": {WRITE: .75, READ: .10, UNRELATED: .15}}
    rows = [_catalog_row(WRITE, sensitivity_level="LOW", required_permission="procurement:write"),
            _catalog_row(READ), _catalog_row(UNRELATED), _catalog_row(WORK_COMPLETE, sensitivity_level="HIGH"),
            _catalog_row(DEMAND_QUERY, sensitivity_level="LOW", tool_name="production_demand_query"),
            _catalog_row(DIAGNOSE_BATCH, semantic_domain="MATERIAL", semantic_object="BATCH",
                         sensitivity_level="LOW", required_permission="inventory:read_write",
                         tool_name="gate_diagnose_batch"),
            _catalog_row(USE_BATCH, semantic_domain="MATERIAL", semantic_object="BATCH",
                         sensitivity_level="LOW", tool_name="material_batch_use"),
            _catalog_row(RECALL_ASSESSMENT, sensitivity_level="HIGH")]
    confirmation_modes = {
        f"{r['id']}:1": "WRITE" if r["intent_code"] in (WRITE, WORK_COMPLETE, USE_BATCH) else "READ"
        for r in rows
    }
    state["confirmation_modes"] = confirmation_modes
    monkeypatch.setattr(api, "get_current_snapshot", lambda: IntentSnapshot(rows=rows))
    monkeypatch.setattr(registry, "get_registry", registry.RegistrySnapshot)
    monkeypatch.setattr(llm_router, "decision_choice_enabled", lambda: False)
    monkeypatch.setattr(llm_router, "aliyun_decision_enabled", lambda: True)
    secret = uuid4().hex
    monkeypatch.setenv("INTERNAL_API_SECRET", secret)
    for setting in ("CLARIFY_THRESHOLD", "READ_THRESHOLD", "MARGIN", "WRITE_THRESHOLD"):
        monkeypatch.delenv("AI_DECISION_FALLBACK_" + setting, raising=False)

    async def aliyun(prompt, choices, **kwargs):
        state["calls"].append("aliyun")
        if state["hop"] in (2, 4):
            raise TimeoutError
        return {code: state["scores"].get(code, 0.0) for code, _ in choices}

    def logprobs(probabilities):
        return {"choices": [{"logprobs": {"content": [{"top_logprobs": [
            {"token": token, "logprob": math.log(p)} for token, p in probabilities if p > 0
        ]}]}}]}

    async def qwen(payload, **kwargs):
        prompt = payload["messages"][1]["content"]
        if payload["max_tokens"] == 32:
            return {"choices": [{"message": {"content": '{"purpose":"CURRENT"}'}}]}
        if payload["max_tokens"] != 1:
            return {"choices": [{"message": {"content": json.dumps({"candidates": state["shortlist"]})}}]}
        if "这句话在对话中是什么动作" in prompt:
            state["calls"].append("act")
            if state["hop"] in (3, 4):
                raise TimeoutError
            letter = {"NEW_TASK": "A", "CHANGE_PARAM": "B", "CANCEL": "D", "NEED_CLARIFY": "E"}[state["act"]]
            return logprobs([(letter, .98)])
        state["calls"].append("qwen_choice")
        if state["hop"] == 4:
            raise TimeoutError
        choices = re.findall(r"^([A-T])\. (\w+)：", prompt, re.M)
        return logprobs([(letter, state["scores"].get(code, 0.0)) for letter, code in choices])

    monkeypatch.setattr(llm_router, "call_aliyun_decision_choice", aliyun)
    matcher = DecisionMatcher()
    monkeypatch.setattr(matcher, "_call", qwen)
    app = FastAPI()
    app.add_middleware(JWTAuthMiddleware, jwt_secret=secret)
    app.include_router(api.router)
    empty = EmptyRetriever()
    app.state.ai_orchestrator = Orchestrator(
        empty, None, None, decision_matcher=matcher,
        config=AIConfig(decision_business_types="FACTORY", decision_fallback="combo", decision_special_options=True),
    )
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        async def post(query, **options):
            result = await client.post("/api/ai/intent/match", headers={
                "X-Internal-Secret": secret, "X-Factory-Id": FACTORY,
            }, json={"factoryId": FACTORY, "userId": "7", "role": "operator", "businessType": "FACTORY",
                     "query": query, "askPolicy": "aggressive", "confirmationModes": confirmation_modes, **options})
            assert result.status_code == 200 and result.json()["success"], result.text
            data = result.json()["data"]
            assert data["timingMs"]["fallbackHop"] == state["hop"]
            assert "aliyun" in state["calls"] and "act" in state["calls"]
            if state["hop"] in (2, 4):
                assert "qwen_choice" in state["calls"]
            return data
        yield post, state


READ_QUERIES = [
    "查看报工审批队列", "查询昨天入库采购单", "查尚未审批的订单", "看看完成入库的单子",
    "看一下入库单审批进度", "看下审批退回的采购单", "统计待审批单据", "汇总入库审批时长",
    "对比两次审批用时", "分析审批流程完成率", "采购单审批状态", "昨日入库明细",
    "采购入库记录", "本周审批清单", "最近完成的审批列表", "采购报工有多少条",
    "今天有哪些订单已完成审批", "谁批准了这张入库申请", "入库审批通过了没", "报工审批完成了没有",
]


# CI uses -k "not e2e": pytest escapes 帮 as \u5e2e in default parameter IDs.
@pytest.mark.parametrize("query", READ_QUERIES, ids=[f"read-{i + 1}" for i in range(len(READ_QUERIES))])
async def test_read_wording_holds_write_and_offers_related_read(recognize, query):
    post, _ = recognize
    data = await post(query)
    assert data["timingMs"]["fallbackReadDirection"] == 1
    assert data["bestMatch"]["intentCode"] == READ
    assert [(c["intentCode"], c["confidence"]) for c in data["topCandidates"]] == [(READ, .10)]
    assert data["requiresConfirmation"] is True
    assert "fallbackWriteHeld" not in data["timingMs"]


WRITE_REQUESTS = [
    "审批采购单PO001", "请审批这张单", "帮我审批今天的采购单", "给我审批这三单",
    "把这两笔采购申请都批准", "我要审批这张采购单", "麻烦通过这笔采购申请",
    "可以审批这张单吗", "能不能帮我批准这张单", "能否把这张单批掉",
    "审批采购单，再查看最新状态", "先批准这张单，然后看一下入库记录",
    "审批哪些由我负责的采购单", "请完成今天的采购审批", "把采购审批状态更新成已通过",
    "给我把这次审批办完", "把已入库的两笔采购单批了", "入库完就批准这张申请",
    "审批这几单，顺便统计用时", "请审批这张单，需要核对多少箱由我确认",
    "签一下入库记录", "录下这笔采购的审批情况", "补一条审批记录", "开个入库审批单",
    "查看采购单并审批", "查一下入库记录后审批这些单",
]


@pytest.mark.parametrize("query", WRITE_REQUESTS, ids=[f"write-{i + 1}" for i in range(len(WRITE_REQUESTS))])
async def test_real_write_keeps_original_first_and_confirmation(recognize, query):
    post, _ = recognize
    data = await post(query)
    assert data["bestMatch"]["intentCode"] == WRITE
    assert data["topCandidates"][0]["confidence"] == .75
    assert data["requiresConfirmation"] is True
    assert data["timingMs"]["fallbackWriteHeld"] == 1
    assert "fallbackReadDirection" not in data["timingMs"]


@pytest.mark.parametrize("hop", [1, 2, 3, 4])
async def test_missing_related_read_asks_without_returning_any_candidate(recognize, hop):
    post, state = recognize
    state["hop"] = hop
    # A zero score or an absent candidate cannot support a read alternative.
    state["scores"][READ] = 0
    if hop == 4:
        state["shortlist"].remove(READ)
    data = await post("查询待审批的采购订单")
    assert data["timingMs"]["fallbackReadDirection"] == data["timingMs"]["decisionNone"] == 1
    assert data["timingMs"]["decisionClarify"] == 1
    assert data["requiresConfirmation"] is True
    assert data["clarificationQuestion"]
    assert data["bestMatch"] is None and data["topCandidates"] == []


async def test_buttons_only_path_offers_related_read_with_zero_confidence(recognize):
    post, state = recognize
    state["hop"] = 4
    data = await post("查询待审批的采购订单")
    assert [c["intentCode"] for c in data["topCandidates"]] == [READ]
    assert data["topCandidates"][0]["confidence"] == 0
    assert data["requiresConfirmation"] is True
    assert data["timingMs"]["fallbackReadDirection"] == data["timingMs"]["fallbackNoSignal"] == 1


async def test_work_reporting_stats_do_not_suggest_completing_a_task(recognize):
    post, state = recognize
    state["shortlist"] = [WORK_COMPLETE, UNRELATED]
    state["scores"] = {WORK_COMPLETE: .91, UNRELATED: .09}
    data = await post("报工产量统计")
    assert data["bestMatch"] is None and data["topCandidates"] == []
    assert data["requiresConfirmation"] is True and data["clarificationQuestion"]
    assert data["timingMs"]["fallbackReadDirection"] == 1


@pytest.mark.parametrize("query, act", [
    ("采购单处理一下", "NEW_TASK"),
    ("How many purchase orders were approved?", "NEW_TASK"),
    ("Quanti ordini di acquisto sono stati approvati?", "NEW_TASK"),
    ("Show the purchase orders for 入库审批记录", "NEW_TASK"),
    ("Mostra gli ordini associati a 入库审批记录", "NEW_TASK"),
])
async def test_no_clear_read_direction_keeps_existing_fallback(recognize, query, act):
    post, state = recognize
    state["act"] = act
    data = await post(query)
    assert data["bestMatch"]["intentCode"] == WRITE
    assert data["requiresConfirmation"] is True
    assert "fallbackReadDirection" not in data["timingMs"]


async def test_continuation_uses_actual_conversation_context(recognize):
    post, state = recognize
    state["act"] = "CHANGE_PARAM"
    query = "查看这张采购单"
    continuation = await post(query, history=[{"role": "user", "content": "审批入库采购单"}])
    assert continuation["bestMatch"]["intentCode"] == WRITE
    assert continuation["requiresConfirmation"] is True
    assert "fallbackReadDirection" not in continuation["timingMs"]
    standalone = await post(query)
    assert standalone["bestMatch"]["intentCode"] == READ
    assert standalone["timingMs"]["fallbackReadDirection"] == 1


async def test_existing_operate_permission_filter_still_runs_at_the_http_boundary(recognize):
    post, _ = recognize
    data = await post("审批采购单PO001", mode="OPERATE", userPermissions=[])
    assert data["bestMatch"]["intentCode"] == UNRELATED
    assert all(c["intentCode"] != WRITE for c in data["topCandidates"])
    assert "fallbackReadDirection" not in data["timingMs"]


async def test_an_existing_read_winner_still_uses_the_read_threshold(recognize):
    post, state = recognize
    state["scores"] = {READ: .48, WRITE: .45, UNRELATED: .07}
    data = await post("查看待审批单据")
    assert data["bestMatch"]["intentCode"] == READ
    assert data["requiresConfirmation"] is False
    assert "fallbackReadDirection" not in data["timingMs"]


@pytest.mark.parametrize("query,code", [
    pytest.param("看看有哪些销售订单还差产量", DEMAND_QUERY, id="shortage-query"),
    pytest.param("帮我看看这批为什么领不了料", DIAGNOSE_BATCH, id="batch-diagnosis"),
    pytest.param("分析这次召回涉及哪些批次", RECALL_ASSESSMENT, id="read-only-skill"),
])
async def test_product_read_selection_keeps_first(recognize, query, code):
    post, state = recognize
    state["shortlist"] = [code, USE_BATCH]
    state["scores"] = {code: .89, USE_BATCH: .11}
    data = await post(query)
    assert data["bestMatch"]["intentCode"] == code
    assert data["topCandidates"][0]["confidence"] == .89
    assert data["requiresConfirmation"] is False
    assert "fallbackReadDirection" not in data["timingMs"]


async def test_actual_material_use_versus_diagnosis(recognize):
    post, state = recognize
    state["shortlist"] = [USE_BATCH, DIAGNOSE_BATCH]
    state["scores"] = {USE_BATCH: .89, DIAGNOSE_BATCH: .11}

    read = await post("看看这批为什么领不了料")
    assert [c["intentCode"] for c in read["topCandidates"]] == [DIAGNOSE_BATCH]
    assert read["requiresConfirmation"] is True
    assert read["timingMs"]["fallbackReadDirection"] == 1

    write = await post("把这批原料领用五箱，然后查询库存状态")
    assert write["bestMatch"]["intentCode"] == USE_BATCH
    assert write["requiresConfirmation"] is True
    assert write["timingMs"]["fallbackWriteHeld"] == 1
    assert "fallbackReadDirection" not in write["timingMs"]


async def test_only_modes_for_the_matching_config_version_drive_the_guard(recognize):
    post, state = recognize
    modes = dict(state["confirmation_modes"])
    del modes[f"{READ}:1"]
    modes[f"{READ}:2"] = "READ"
    data = await post("查询待审批的采购订单", confirmationModes=modes)
    assert data["bestMatch"] is None and data["topCandidates"] == []
    assert data["requiresConfirmation"] is True and data["clarificationQuestion"]
    assert data["timingMs"]["fallbackReadDirection"] == 1


async def test_older_callers_keep_legacy_write_confirmation(recognize):
    post, _ = recognize
    data = await post("查询待审批的采购订单", confirmationModes=None)
    assert data["bestMatch"]["intentCode"] == WRITE
    assert data["requiresConfirmation"] is True
    assert data["timingMs"]["fallbackWriteHeld"] == 1
    assert "fallbackReadDirection" not in data["timingMs"]
