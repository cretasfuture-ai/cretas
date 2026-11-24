"""R12 integration through the production SSE handler with synthetic uploads."""
import json
from dataclasses import replace
from unittest.mock import AsyncMock

import pandas as pd
import pytest
from starlette.requests import Request

from common import factory_secrecy, smartbi_analysis_cache
from smartbi.api import chat
from smartbi.services.upload_ask import stream
from smartbi.services.upload_ask.capability import Factory, Upload
from smartbi.services.upload_ask.candidates import ProposalConfig
from smartbi.services.upload_ask.plan import Measure, Plan
from tests.analysis_cache_fixtures import MemoryCache


QUESTION = "这些重量合计多少？"
METRIC = "重量 (kg)"


class Harness:
    locale = "zh-CN"
    confidential = False
    ambiguous = False
    factory = "F006"
    user = 1

    def __init__(self, monkeypatch):
        self.calls = []
        self.pool = MemoryCache()
        self.upload = Upload("41", self.factory, "演示表", "v1", pd.DataFrame({METRIC: [2, 4]}))
        self.load = AsyncMock(side_effect=lambda *_: self.upload)
        self.price = AsyncMock(return_value=True)
        self.plan = Plan(measures=[Measure(id="m1", col=METRIC, agg="sum")])
        monkeypatch.setenv("SMARTBI_UPLOAD_ASK_R12_FACTORIES", "F006,F007")
        monkeypatch.setenv("JWT_SECRET", "r12-fake-test-secret-no-production-use")
        monkeypatch.setattr(chat, "_require_owned_upload_id", AsyncMock(return_value=41))
        monkeypatch.setattr(chat, "can_view_insight_prices", self.price)
        monkeypatch.setattr(stream, "source", self.load)
        monkeypatch.setattr(stream, "configured_factory", self.config)
        monkeypatch.setattr(factory_secrecy, "process_secret_inert", self.secret_inert)
        monkeypatch.setattr(factory_secrecy, "egress_redaction_on", AsyncMock(return_value=False))
        monkeypatch.setattr(smartbi_analysis_cache, "get_cache", lambda: self.pool)

    async def secret_inert(self, _factory):
        return not self.confidential

    def config(self, factory_id):
        return Factory(factory_id, False, proposal_config=ProposalConfig("test-model"),
                       proposal_transport=self.propose, decision_transport=self.decide)

    async def propose(self, _request):
        self.calls.append("propose")
        second = Plan(measures=[Measure(id="m1", col=METRIC, agg="mean")])
        return {"first": {"table": "41", "plan": self.plan.model_dump(mode="json")},
                "second": {"table": "41", "plan": second.model_dump(mode="json")} if self.ambiguous else None}

    async def decide(self, request):
        self.calls.append(request.slot)
        ids = [key for key, _ in request.choices]
        if request.slot == "plan_pick" and self.ambiguous:
            return dict(zip(ids, [.55, .45] + [0] * (len(ids) - 2)))
        return {key: float(i == 0) for i, key in enumerate(ids)}

    async def open(self, *, question=QUESTION, token=None):
        scope = {"type": "http", "headers": [(b"accept-language", self.locale.encode())],
                 "state": {"factory_id": self.factory, "user_id": self.user,
                           "role": "factory_super_admin", "auth_method": "jwt"}}
        response = await chat.general_analysis_stream(chat.GeneralAnalysisRequest(
            sheet_id="41", query=question, upload_choice=token), Request(scope))
        assert response.headers["content-language"] == self.locale
        return response.body_iterator

    async def ask(self, **kwargs):
        events = []
        async for raw in await self.open(**kwargs):
            event, data = raw.splitlines()[:2]
            events.append((event.removeprefix("event: "), json.loads(data.removeprefix("data: "))))
        assert events[-1][0] == "done"
        return events, events[-1][1]


@pytest.fixture
def harness(monkeypatch):
    return Harness(monkeypatch)


def test_rollout_is_off_by_default_and_only_f006_can_enable(monkeypatch):
    monkeypatch.delenv("SMARTBI_UPLOAD_ASK_R12_FACTORIES", raising=False)
    assert not stream.enabled("F006")
    monkeypatch.setenv("SMARTBI_UPLOAD_ASK_R12_FACTORIES", "F006, F007")
    assert stream.enabled("F006") and not stream.enabled("F007")


@pytest.mark.parametrize("factory", ["F006", "F007"])
async def test_confidential_sends_no_upload_to_provider_or_cache(harness, factory):
    harness.factory = factory
    harness.confidential = True
    _, denied = await harness.ask()
    assert denied["reason"] == "confidential_unsupported"
    assert harness.load.await_count == harness.price.await_count == len(harness.calls) == 0
    assert not harness.pool.values
    harness.factory = "F006"
    harness.confidential = False
    events, allowed = await harness.ask()
    assert allowed["success"] and allowed["uploadAskStatus"] == "result"
    assert "propose" in harness.calls and "plan_pick" in harness.calls
    chunks = [text for event, text in events if event == "chunk"]
    assert len(chunks) >= 2 and "".join(chunks) == allowed["answer"]


async def test_cache_separates_route_language_and_user(harness):
    config = harness.config("F006")
    scope = smartbi_analysis_cache.AnalysisScope("F006", "factory_super_admin")
    key = stream.cache_key(scope, 1, harness.upload, QUESTION, (), config, "zh-CN")
    legacy = smartbi_analysis_cache.result_key(scope, "chat-general-sse",
             (1, "41", harness.upload.version, (), "zh-CN", QUESTION), prompt_version="plan-v1",
             model_version=f"{config.proposal_config.model}/{config.decision_pair}", question=QUESTION)
    assert key != legacy
    assert key != stream.cache_key(scope, 1, harness.upload, QUESTION, (), config, "it-IT")
    _, first = await harness.ask()
    _, hit = await harness.ask()
    assert not first["cacheHit"] and hit["cacheHit"]
    assert harness.calls.count("propose") == 1
    harness.locale = "en-US"
    _, translated = await harness.ask()
    assert not translated["cacheHit"] and "Calculation" in translated["answer"]
    harness.user = 2
    _, other = await harness.ask()
    assert not other["cacheHit"] and harness.calls.count("propose") == 3


async def test_clicked_choice_revalidates_and_executes_without_new_decision(harness, monkeypatch):
    harness.ambiguous = True
    _, clarify = await harness.ask()
    assert clarify["uploadAskStatus"] == "clarify" and not harness.pool.values
    choices = clarify["blocks"]["items"][0]["followUps"]
    assert len(choices) == 2 and choices[0]["label"] != choices[1]["label"]
    choice = choices[0]["uploadChoice"]
    model_calls = harness.calls[:]
    _, done = await harness.ask(question=choices[0]["question"], token=choice)
    assert done["uploadAskStatus"] == "result" and "6.00" in done["answer"]
    assert model_calls == harness.calls and not harness.pool.values

    harness.user = 3
    assert (await harness.ask(token=choice))[1]["reason"] == "invalid_choice"
    harness.user = 1
    assert (await harness.ask(token=choice, question="Different question"))[1]["reason"] == "invalid_choice"
    head, body, signature = choice.split(".")
    forged = ".".join((head, body, ("B" if signature[0] == "A" else "A") + signature[1:]))
    assert (await harness.ask(token=forged))[1]["reason"] == "invalid_choice"
    harness.upload = replace(harness.upload, version="v2")
    assert (await harness.ask(token=choice))[1]["reason"] == "invalid_choice"
    harness.upload = replace(harness.upload, version="v1")
    monkeypatch.setattr(stream, "CHOICE_TTL", -1)
    _, expired_prompt = await harness.ask()
    expired = expired_prompt["blocks"]["items"][0]["followUps"][0]["uploadChoice"]
    assert (await harness.ask(token=expired))[1]["reason"] == "invalid_choice"


async def test_verified_chinese_prefix_reaches_asgi_before_foreign_sentence(harness, monkeypatch):
    async def wrong_language(*args, **kwargs):
        return {"answer": "源表已计算。Valid-looking foreign prose follows here.\n还有未核对的内容。",
                "success": True, "charts": [], "uploadAskStatus": "result", "source": stream.SOURCE}

    monkeypatch.setattr(stream, "evaluate", wrong_language)
    events, done = await harness.ask()
    assert events[1] == ("chunk", "源表已计算。")
    assert "foreign prose" not in json.dumps(events)
    assert done["incomplete"] and not harness.pool.values


def test_yield_columns_have_a_ratio_only_with_unambiguous_components():
    frame = pd.DataFrame({"投料重量(千克)": [100, 50], "成品重量(千克)": [75, 45], "实际出成率(%)": [75, 90]})
    upload = Upload("1", "F006", "A", "v1", frame)
    rate = upload.schema().fields["实际出成率(%)"]
    assert (rate.num, rate.den, rate.unit) == (("成品重量(千克)",), ("投料重量(千克)",), "%")
    ambiguous = replace(upload, frame=frame.assign(投料量=[110, 60]))
    assert ambiguous.schema().fields["实际出成率(%)"].num == ()
