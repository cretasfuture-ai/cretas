import json

import pytest

from smartbi.api import chat
from smartbi.services.llm_answer_cache import LlmAnswerCache
from tests import test_weimei_retest_r4 as wire


UPLOAD = 5336
ROWS = [
    {"日期": "2026-05-01", "产品": "A01", "观测重量(kg)": 1234.5, "备用重量(kg)": 999},
    {"日期": "2026-05-02", "产品": "B02", "观测重量(kg)": 1234.5, "备用重量(kg)": 888},
]
FIELDS = [("日期", False, False, True), ("产品", False, True, False),
          ("观测重量(kg)", True, False, False), ("备用重量(kg)", True, False, False)]
PLAN = {
    "intent": "compute",
    "filters": [{"col": "产品", "op": "==", "value": "A01"}],
    "metrics": [{"func": "sum", "col": "观测重量(kg)"}],
}


@pytest.mark.asyncio
@pytest.mark.parametrize(("locale", "query", "value"), [
    ("zh-CN", "A01 的观测重量是多少？", "1,234.50 kg"),
    ("en-US", "What is the observed weight for A01?", "1,234.50 kg"),
    ("it-IT", "Qual è il peso osservato per A01?", "1.234,50 kg"),
])
async def test_bound_plan_is_rendered_after_completion_without_narrative(monkeypatch, locale, query, value):
    sent = []

    async def select(_generator, prompt, _system):
        assert all(event not in {"chunk", "done"} for event, _ in sent)
        candidate, = json.loads(prompt)["candidates"]
        assert candidate["unit"] == "kg"
        assert candidate["numerator"][0]["filters"] == [["产品", "==", "A01"]]
        # A mistaken secondary selection and arbitrary advice cannot add prose.
        return json.dumps({"decision": "match", "selections": [
            {"id": candidate["id"]}, {"id": "unsupported", "text": "日均 99000 kg"},
        ]})

    monkeypatch.setattr(chat, "_select_upload_facts", select)
    events, done, narrative, _ = await wire.ask(
        monkeypatch, query, {UPLOAD: (ROWS, FIELDS)}, sheet_id=str(UPLOAD),
        plans=[PLAN], answer="先发未绑定 77777 kg", post=True, locale=locale, observe_event=sent.append,
    )
    assert not narrative
    assert "A01" in done["answer"] and value in done["answer"]
    assert "B02" not in done["answer"]
    assert "".join(body for event, body in events if event == "chunk") == done["answer"]
    assert "77777" not in str(events) and "99000" not in str(events)


@pytest.mark.asyncio
@pytest.mark.parametrize(("mismatch", "locale"), [
    ("unit", "zh-CN"), ("group", "en-US"), ("window", "it-IT"),
])
async def test_equal_number_does_not_authorize_a_stale_scope(monkeypatch, mismatch, locale):
    from smartbi.services.row_level_qa import RowLevelOutcome, execute_plan, validate_plan
    from smartbi.services.upload_answer_binding import _executed_selections
    import pandas as pd

    frame = pd.DataFrame(ROWS)
    foreign_plan = {**PLAN}
    if mismatch == "unit":
        frame = frame.rename(columns={"观测重量(kg)": "观测重量(吨)"})
        foreign_plan["metrics"] = [{"func": "sum", "col": "观测重量(吨)"}]
    elif mismatch == "group":
        foreign_plan["filters"] = [{"col": "产品", "op": "==", "value": "B02"}]
    else:
        foreign_plan["filters"] = [*PLAN["filters"], {"col": "日期", "op": "==", "value": "2026-05-01"}]
    validated = validate_plan(foreign_plan, frame)
    result = execute_plan(frame, validated)
    assert float(result.facts[0].value) == 1234.5
    prior, = _executed_selections(RowLevelOutcome("computed", plan=validated, result=result))

    async def select(*_):
        return json.dumps({"decision": "match", "selections": [{"id": prior.id}]})

    monkeypatch.setattr(chat, "_select_upload_facts", select)
    events, done, narrative, _ = await wire.ask(
        monkeypatch, "Report the total observed weight for A01 alone.", {UPLOAD: (ROWS, FIELDS)}, sheet_id=str(UPLOAD),
        plans=[PLAN], answer="1234.50 kg", post=True, locale=locale,
    )
    assert not narrative and done["incompleteReason"] == "no_usable_plan"
    assert not any(character.isdecimal() for character in done["answer"])
    assert "".join(body for event, body in events if event == "chunk") == done["answer"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("failure", "reason"), [
    ("no_plan", "no_usable_plan"),
    ("incomplete", "provider_incomplete"),
    ("deadline", "deadline_exceeded"),
    ("no_selection", None),
])
async def test_sse_failure_and_fallback_skip_legacy_text_cache(monkeypatch, failure, reason):
    cache_reads = []

    async def old_cache(*_args, **_kwargs):
        cache_reads.append(True)
        return {"answer_text": "之前是 99000 kg", "charts": [], "hit_count": 4}

    async def select(*_):
        if failure == "deadline":
            raise TimeoutError
        if failure == "incomplete":
            return ""
        return '{"decision":"match","selections":[]}'

    monkeypatch.setattr(LlmAnswerCache, "get", old_cache)
    monkeypatch.setattr(chat, "_select_upload_facts", select)
    events, done, narrative, _ = await wire.ask(
        monkeypatch, "A01 的观测重量是多少？", {UPLOAD: (ROWS, FIELDS)}, sheet_id=str(UPLOAD),
        plans=[{"intent": "none"} if failure == "no_plan" else PLAN], answer="猜测 88000 kg",
    )
    assert not narrative and not cache_reads
    assert done.get("incompleteReason") == reason
    assert ("1,234.50 kg" in done["answer"]) is (reason is None)
    assert "99000" not in str(events) and "88000" not in str(events)


@pytest.mark.asyncio
async def test_missing_upload_rows_cannot_fall_through_to_direct_text(monkeypatch):
    events, done, narrative, calls = await wire.ask(
        monkeypatch, "请计算 A01 的观测重量", {UPLOAD: ([], FIELDS)}, sheet_id=str(UPLOAD),
        request_options={"upload_explicitly_selected": True}, plans=[PLAN], answer="无源猜测 88000 kg",
    )
    assert not narrative and not calls
    assert done["incompleteReason"] == "no_source"
    assert "88000" not in str(events)


@pytest.mark.asyncio
async def test_literal_null_filter_cannot_publish_as_a_missing_count(monkeypatch):
    null_plan = {**PLAN, "filters": [{"col": "备用重量(kg)", "op": "==", "value": None}]}

    async def select(*_):
        return '{"decision":"match","selections":[]}'

    monkeypatch.setattr(chat, "_select_upload_facts", select)
    events, done, _, _ = await wire.ask(
        monkeypatch, "备用重量没填的记录有几条？", {UPLOAD: (ROWS, FIELDS)}, sheet_id=str(UPLOAD),
        plans=[null_plan],
    )
    assert done["incompleteReason"] == "no_usable_plan"
    assert not any(character.isdecimal() for character in done["answer"])


@pytest.mark.asyncio
async def test_exact_plan_does_not_require_a_second_model_to_publish(monkeypatch):
    async def fail(*_):
        pytest.fail("An explicitly resolved, executed plan reached a second model")

    monkeypatch.setattr(chat, "_select_upload_facts", fail)
    events, done, _, _ = await wire.ask(
        monkeypatch, "请合计 A01 的观测重量", {UPLOAD: (ROWS, FIELDS)}, sheet_id=str(UPLOAD),
        plans=[{**PLAN, "publish": "exact"}],
    )
    assert "A01" in done["answer"] and "1,234.50 kg" in done["answer"] and "B02" not in done["answer"]
    assert "".join(text for event, text in events if event == "chunk") == done["answer"]


def test_calendar_day_total_averages_days_and_returns_all_extreme_ties():
    from smartbi.services.row_level_qa import execute_plan, validate_plan
    import pandas as pd

    frame = pd.DataFrame({"日期": ["2026-05-01", "2026-05-01", "2026-05-02", "2026-05-03"],
                          "重量(kg)": [4, 5, 9, 3]})
    base = {"kind": "calendar", "col": "重量(kg)", "window": {"col": "日期"}}

    def facts(operation):
        plan = validate_plan({"intent": "compute", "operation": {**base, "aggregate": operation}}, frame)
        return execute_plan(frame, plan).facts

    mean, = facts("mean_day_total")
    assert mean.value == 7 and mean.unit == "kg"
    winners = facts("max_day_total")
    assert [(fact.group, fact.value, fact.unit) for fact in winners] == [
        ((("日期", "2026-05-01"),), 9, "kg"), ((("日期", "2026-05-02"),), 9, "kg"),
    ]


@pytest.mark.asyncio
async def test_writeback_records_only_the_published_bound_answer(monkeypatch):
    class WithUser(wire._Request):
        def __init__(self):
            super().__init__()
            self.state.user_id = 98

    written = []

    async def select(*_):
        return '{"decision":"match","selections":[]}'

    monkeypatch.setattr(wire, "_Request", WithUser)
    monkeypatch.setattr(chat, "_select_upload_facts", select)
    monkeypatch.setattr(chat, "_v2_writeback_bg", lambda *args, **kwargs: written.append(kwargs))
    _, done, _, _ = await wire.ask(
        monkeypatch, "A01 的观测重量是多少？", {UPLOAD: (ROWS, FIELDS)}, sheet_id=str(UPLOAD),
        request_options={"session_id": "bound-test"}, plans=[PLAN], answer="未发布文本 88888 kg",
    )
    assert len(written) == 1
    assert written[0]["answer"] == done["answer"] and written[0]["upload_id"] == UPLOAD
    assert "88888" not in written[0]["answer"]


@pytest.mark.asyncio
async def test_missing_metric_emits_fixed_reason_without_echoing_model_label(monkeypatch):
    events, done, _, _ = await wire.ask(
        monkeypatch, "A01 的观测重量是多少？", {UPLOAD: (ROWS, FIELDS)}, sheet_id=str(UPLOAD),
        plans=[{"intent": "no_metric", "missing": "替代结果 88888 kg"}], post=True, locale="en-US",
    )
    assert done["incompleteReason"] == "missing_metric"
    assert "lacks the required fields" in done["answer"] and "88888" not in str(events)


@pytest.mark.asyncio
@pytest.mark.parametrize(("prices", "poison_plan", "poison_render"), [
    (True, None, False), (False, None, False), (False, "售价773311元", False), (False, 773311, False),
    (False, None, True),
], ids=["priced", "restricted", "price-string", "unrequested-number", "final-money"])
async def test_json_upload_and_restricted_stream_bypass_narrative(monkeypatch, prices, poison_plan, poison_render):
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient
    from auth_middleware import JWTAuthMiddleware
    from tests.analysis_cache_fixtures import text_with_stop
    from tests.test_chart_insight_answer_cache import SECRET, headers

    rows = [{"产品": "A01", "销量": 7, "收入": 998877}] * 200 + [
        {"产品": "665544", "销量": 5, "收入": 887766},
    ]
    tables = {UPLOAD: (rows, [("销量", True, False, False), ("收入", True, False, False)])}

    async def pool():
        return wire._Pool(wire.FakeConn(tables, []))

    async def permission(_):
        return prices

    captured = []

    async def select(_generator, prompt, _system):
        captured.append(prompt)
        if not prices:
            assert all(value not in prompt for value in ("998877", "887766", "665544", "773311"))
        if "candidates" in prompt:
            assert not poison_plan
            return '{"decision":"match","selections":[]}'
        if not prices:
            assert "收入" not in prompt
        if poison_plan:
            return json.dumps({"intent": "compute", "metrics": [{"func": "sum", "col": "销量"}],
                               "filters": [{"col": "销量", "op": ">=", "value": poison_plan}]})
        return '{"intent":"compute","metrics":[{"func":"sum","col":"销量"}]}'

    async def forbidden(*args, **kwargs):
        pytest.fail("The owned upload reached the free-text model")

    monkeypatch.setattr("smartbi.config.get_pg_pool", pool)
    monkeypatch.setattr(chat, "can_view_insight_prices", permission)
    monkeypatch.setattr(chat, "_select_upload_facts", select)
    monkeypatch.setattr(chat, "text_with_finish_reason", text_with_stop)
    monkeypatch.setattr(chat.InsightGenerator, "_call_llm_stream_text", forbidden)
    if poison_render:
        monkeypatch.setattr("smartbi.services.upload_answer_binding._render_selected", lambda *_: "$773311.00")
    app = FastAPI()
    app.add_middleware(JWTAuthMiddleware, jwt_secret=SECRET)
    app.include_router(chat.router, prefix="/api/chat")
    request = {"query": "What is the sum of the sales volume column?", "sheet_id": str(UPLOAD),
               "upload_explicitly_selected": True}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        reply = await client.post("/api/chat/general-analysis", json=request,
                                  headers={**headers(wire.FACTORY, stream=True), "Accept-Language": "en-US"})
        assert reply.status_code == 200
        body = reply.json()["answer"]
        assert ("1,405.00" in body) is (poison_plan is None and not poison_render)
        assert all(value not in body for value in ("998877", "887766", "665544", "773311"))
        if not prices:
            reply = await client.post("/api/chat/general-analysis-stream", json=request,
                                      headers={**headers(wire.FACTORY, stream=True), "Accept-Language": "en-US"})
            events = wire._parse_sse(reply.text)
            assert next(body for event, body in events if event == "done")["answer"] == body
            assert all(value not in reply.text for value in ("998877", "887766", "665544", "773311"))
    if not prices:
        assert all(value not in prompt for prompt in captured for value in ("998877", "887766", "665544", "773311"))
    if poison_plan:
        assert len(captured) == 2 and all("candidates" not in prompt for prompt in captured)
