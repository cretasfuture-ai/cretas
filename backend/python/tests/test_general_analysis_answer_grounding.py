import pytest

from tests.test_weimei_retest_r4 import _clean_agg_cache, ask  # noqa: F401


@pytest.fixture(autouse=True)
def local_dependencies(monkeypatch):
    async def no_vector_matches(*args, **kwargs):
        return []

    monkeypatch.setattr("smartbi.services.template_rag.cosine_topk", no_vector_matches)


def fields(rows):
    return [(name, isinstance(value, (int, float)), isinstance(value, str), name == "日期")
            for name, value in rows[0].items()]


async def run(monkeypatch, query, rows, answer, plan=None):
    events, done, prompts, _ = await ask(
        monkeypatch, query, {71: (rows, fields(rows))}, sheet_id="71", answer=answer,
        plans=[plan] if plan else None,
    )
    assert done["success"] and len(prompts) == 1
    assert [data for event, data in events if event == "charts"] == ([done["charts"]] if done["charts"] else [])
    return done, prompts[0]


@pytest.mark.parametrize(("locale", "measurement", "judgment", "notice"), [
    ("zh-CN", "温度范围 31–43.2℃", "温湿度均正常，无异常。", "阈值"),
    ("en-US", "The temperature ranged from 31 to 43.2 °C.", "Temperature is within normal limits.", "threshold"),
    ("it-IT", "La temperatura è compresa tra 31 e 43,2 °C.", "La temperatura rientra nella norma.", "soglie"),
    ("it-IT", "La temperatura è compresa tra 31 e 43,2 °C.", "I valori sono normali.", "soglie"),
])
async def test_threshold_judgment_needs_source_threshold(monkeypatch, locale, measurement, judgment, notice):
    from tests import test_weimei_retest_r4 as fixture

    monkeypatch.setattr(fixture._Request, "headers", {"Accept-Language": locale}, raising=False)
    rows = [{"日期": "2024-11-05", "温度℃": 31}, {"日期": "2024-11-06", "温度℃": 43.2}]
    answer = f"{measurement}，{judgment}" if locale == "zh-CN" else f"{measurement} {judgment}"
    done, _ = await run(monkeypatch, "温度有无异常？", rows, answer)
    assert done["answer_corrected"]
    assert judgment not in done["answer"] and measurement in done["answer"] and notice in done["answer"]


async def test_matching_source_threshold_keeps_judgment(monkeypatch):
    rows = [{"日期": "2024-11-05", "温度℃": 31, "温度上限℃": 40}]
    answer = "最高温度为 31℃，未超标。"
    done, _ = await run(monkeypatch, "温度有无异常？", rows, answer)
    assert done["answer"] == answer and not done["answer_corrected"]


async def test_unrelated_threshold_does_not_authorize_humidity_judgment(monkeypatch):
    rows = [{"日期": "2024-11-05", "湿度%": 81, "温度上限℃": 40}]
    done, _ = await run(monkeypatch, "湿度有无异常？", rows, "湿度为 81%，未超标。")
    assert done["answer_corrected"] and "湿度为 81%" in done["answer"] and "未超标" not in done["answer"]


@pytest.mark.parametrize(("count", "share", "corrected"), [(553, 46.1, True), (3, 70, True),
                                                              (4, 80, True), (3, 60, False)])
async def test_group_counts_and_shares_follow_full_table(monkeypatch, count, share, corrected):
    rows = [{"车间": "乙", "状态": "齐全"}] * 200
    rows += [{"车间": group, "状态": "缺失"} for group in ("甲", "甲", "甲", "乙", "乙")]
    plan = {"intent": "compute", "filters": [{"col": "状态", "op": "==", "value": "缺失"}],
            "group_by": ["车间"], "metrics": [{"func": "count", "name": "缺失趟次"}]}
    answer = f"共有 **5 趟** 未登记。\n\n其中甲车间共 **{count} 趟**，占 **{share}%**。"
    done, prompt = await run(monkeypatch, "有多少趟未登记？", rows, answer, plan)
    assert "| 甲 | 3 |" in prompt
    assert "共有 **5 趟**" in done["answer"]
    assert done["answer_corrected"] is corrected
    if corrected:
        assert "程序核对" in done["answer"] and f"**{count} 趟**，占 **{share}%**" not in done["answer"]
    else:
        assert done["answer"] == answer


async def test_wrong_explicit_total_is_corrected_from_filtered_rows(monkeypatch):
    rows = [{"状态": status} for status in ("缺失", "缺失", "齐全")]
    plan = {"intent": "compute", "filters": [{"col": "状态", "op": "==", "value": "缺失"}],
            "metrics": [{"func": "count", "name": "缺失趟次"}]}
    done, _ = await run(monkeypatch, "有多少趟未登记？", rows, "共有 **5 趟** 未登记。", plan)
    assert done["answer_corrected"] and "共有 **2 趟**" in done["answer"] and "程序核对" in done["answer"]


async def test_source_supported_reason_rollup_and_share_are_preserved(monkeypatch):
    rows = [{"机台": machine, "停机原因": reason, "停机分钟": duration}
            for machine, reason, duration in [("甲线", "传送带", 300), ("甲线", "伺服报警", 243),
                                              ("甲线", "其他", 441), ("乙线", "换线", 37)]]
    plan = {"intent": "compute", "group_by": ["机台"], "breakdown_by": "停机原因",
            "metrics": [{"func": "sum", "col": "停机分钟", "name": "停机时长"}]}
    answer = "甲线停机最长，合计 984 分钟。甲线的传送带和伺服报警合计 543 分钟，占本机总停机时间的 55.2%。"
    done, prompt = await run(monkeypatch, "哪台机停机时间最长？主要是什么原因？", rows, answer, plan)
    assert "传送带=300" in prompt and "伺服报警=243" in prompt
    assert done["answer"] == answer and not done["answer_corrected"]


@pytest.mark.parametrize("mixed", [True, False])
async def test_percentage_never_shares_scaled_weight_axis(monkeypatch, mixed):
    rows = [{"日期": "2024-11-05", "良品kg": 317273.3, "出成率": 0.9742},
            {"日期": "2024-11-06", "良品kg": 126010.3, "出成率": 0.9187}]
    query = "产量与出成率趋势" if mixed else "出成率趋势"
    done, _ = await run(monkeypatch, query, rows, "出成率最高为 97.42%。")
    option = done["charts"][-1]["option"]
    names = [series["name"] for series in option["series"]]
    if mixed:
        assert names == ["良品kg", "出成率"]
        assert option["yAxis"][0]["axisLabel"]["formatter"] == "{value}万kg"
        assert option["yAxis"][1]["name"] == "%"
        weight, rate = option["series"]
        assert weight.get("yAxisIndex", 0) == 0 and rate["yAxisIndex"] == 1
        assert rate["data"] == [97.42, 91.87] and rate["label"]["formatter"] == "{c}%"
        assert "{c0}万kg" in option["tooltip"]["formatter"] and "{c1}%" in option["tooltip"]["formatter"]
    else:
        assert names == ["出成率"]
        assert option["yAxis"]["name"] == "%"
        assert option["series"][0]["data"] == [97.42, 91.87]


@pytest.mark.parametrize(("asked", "available"), [("停机", True), ("停机", False), ("开机", True)])
async def test_machine_chart_matches_requested_metric(monkeypatch, asked, available):
    rows = [{"机台": "甲线", "实际开机分钟": 96, "停机原因": "换线"},
            {"机台": "乙线", "实际开机分钟": 84, "停机原因": "故障"},
            {"机台": "丙线", "实际开机分钟": 75, "停机原因": "故障"}]
    if available:
        for minutes, row in enumerate(rows, start=1):
            row["停机时长"] = minutes
    done, _ = await run(monkeypatch, f"哪台机{asked}时间最长？", rows, "已核查机台记录。")
    if available:
        names = {series["name"] for chart in done["charts"] for series in chart["option"]["series"]}
        assert names == ({"停机时长"} if asked == "停机" else {"实际开机分钟"})
    else:
        assert done["charts"] == [] and "未出图" in done["answer"]


@pytest.mark.parametrize(("asked", "wanted"), [("良品", "良品kg"), ("报废", "废品kg"),
                                              ("计划产量", "计划产量kg"), ("实际产量", "实际产量kg")])
async def test_quality_and_plan_axes_do_not_use_the_opposite_measure(monkeypatch, asked, wanted):
    rows = [{"班组": "甲线", "废品kg": 2, "良品kg": 80, "计划产量kg": 100, "实际产量kg": 82},
            {"班组": "乙线", "废品kg": 5, "良品kg": 95, "计划产量kg": 125, "实际产量kg": 100}]
    done, _ = await run(monkeypatch, f"各组{asked}对比", rows, "已核查班组记录。")
    names = {s["name"] for chart in done["charts"] for s in chart["option"]["series"]}
    assert wanted in names
    assert not names.intersection({"良品kg": {"废品kg"}, "废品kg": {"良品kg"},
                                  "计划产量kg": {"实际产量kg"}, "实际产量kg": {"计划产量kg"}}[wanted])


async def test_explicit_plan_actual_comparison_keeps_both_axes_measures(monkeypatch):
    rows = [{"班组": "甲线", "计划产量kg": 100, "实际产量kg": 82},
            {"班组": "乙线", "计划产量kg": 125, "实际产量kg": 100}]
    done, _ = await run(monkeypatch, "按班组对比计划与实际差多少？", rows, "已核查班组记录。")
    names = {s["name"] for chart in done["charts"] for s in chart["option"]["series"]}
    assert names == {"计划产量kg", "实际产量kg"}


@pytest.mark.parametrize(("query", "rows", "answer"), [
    ("11月总产量多少公斤？一共几批？",
     [{"日期": "2024-11-05", "批次数": 42, "良品kg": 91010.1},
      {"日期": "2024-11-06", "批次数": 54, "良品kg": 226263.2}],
     "11月共 96 批，良品合计 317,273.3 kg。"),
    ("11月哪天出成率最低？当天废品多少公斤？",
     [{"日期": "2024-11-05", "出成率": 0.902, "废品kg": 1381},
      {"日期": "2024-11-06", "出成率": 0.973, "废品kg": 800}],
     "2024-11-05 的出成率最低，为 90.20%，当天废品 1,381 kg。"),
    ("这两天分别拌料几趟？",
     [{"日期": "2024-11-05", "品名": "猪肩肉", "拌料趟数": 3},
      {"日期": "2024-11-06", "品名": "鸡肉蔬菜", "拌料趟数": 5}],
     "11-05 猪肩肉 3 趟，11-06 鸡肉蔬菜 5 趟，合计 8 趟。"),
    ("11月哪天人数最多？",
     [{"日期": "2024-11-05", "人数": 52, "良品kg": 120},
      {"日期": "2024-11-06", "人数": 47, "良品kg": 150}],
     "2024-11-05 的人数最多，为 52 人。"),
], ids=["output-total", "lowest-yield", "two-day-count", "headcount"])
async def test_supported_business_answers_remain_intact(monkeypatch, query, rows, answer):
    done, _ = await run(monkeypatch, query, rows, answer)
    assert done["answer"] == answer and not done["answer_corrected"]


@pytest.mark.parametrize("factory", [True, False])
async def test_staff_and_duration_are_grounded(monkeypatch, factory):
    rows = [{"日期": "2024-11-05", "作业人数": 52, "实产kg": 20}] if factory else [
        {"日期": "2024-11-05", "客流量": 52, "试点天数": 14}]
    answer = "共 52 人。\n\n## 行动建议\n- 核查 10 月客流量变化，实施时长：**14 天试点**。"
    done, _ = await run(monkeypatch, "看人数并给出建议", rows, answer)
    assert "52 人" in done["answer"]
    if factory:
        assert done["answer_corrected"] and "14" not in done["answer"] and "客流量" not in done["answer"]
        assert "10 月作业人数" in done["answer"]
    else:
        assert done["answer"] == answer and not done["answer_corrected"]


async def test_old_answer_cache_misses_and_new_results_are_reused_per_factory_and_sheet(monkeypatch):
    import smartbi.api.chat as chat
    from common import smartbi_analysis_cache as storage
    from tests import test_weimei_retest_r4 as fixture
    from tests.analysis_cache_fixtures import MemoryCache

    cache = MemoryCache()
    monkeypatch.setattr(storage, "get_cache", lambda: cache)
    identity = fixture._Request.__init__
    factory = "QA-SYNTHETIC-A"
    query = "温度有无异常？"
    old_answer = "温度完全正常。"
    rows = [{"日期": "2024-11-05", "温度℃": 31}, {"日期": "2024-11-06", "温度℃": 43.2}]
    tables = {71: (rows, fields(rows)), 72: (rows, fields(rows))}

    def authenticated(request):
        identity(request)
        request.state.factory_id = factory
        request.state.auth_method = "jwt"

    monkeypatch.setattr(fixture._Request, "__init__", authenticated)
    key_for_result = chat.result_key

    def seed_previous_version(scope, surface, data, **kwargs):
        if surface == "chat-general-sse":
            prior = key_for_result(scope, surface, data, **{**kwargs, "prompt_version": "chat-general-sse-v1"})
            cache.values[prior.field] = ("previous", {"answer": old_answer, "success": True, "charts": []})
        return key_for_result(scope, surface, data, **kwargs)

    monkeypatch.setattr(chat, "result_key", seed_previous_version)

    async def request(sheet_id):
        _, done, prompts, _ = await ask(monkeypatch, query, tables, sheet_id=sheet_id,
                                      answer="温度范围 31–43.2℃，温度完全正常。")
        return done, prompts

    first, prompts = await request("71")
    assert first["cacheHit"] is False and first["answer_corrected"] and len(prompts) == 1
    assert old_answer not in first["answer"] and "阈值" in first["answer"]
    previous_factory = factory
    factory = "QA-SYNTHETIC-B"
    for sheet_id in ("71", "72"):
        fresh, prompts = await request(sheet_id)
        replay, hits = await request(sheet_id)
        assert fresh["cacheHit"] is False and len(prompts) == 1
        assert replay["cacheHit"] is True and hits == [] and replay["answer"] == fresh["answer"]
    factory = previous_factory
    replay, hits = await request("71")
    assert replay["cacheHit"] is True and hits == [] and replay["cacheToken"] == first["cacheToken"]


def test_non_stream_http_answer_and_insights_are_verified(monkeypatch):
    import smartbi.api.chat as chat
    from tests.test_chat_general_analysis_no_capture import INTERNAL, ROUTE, _client

    async def granted(_request):
        return True

    async def insights(*args, **kwargs):
        return {"summary": "温度范围 31–43.2℃，全部正常。", "insights": [{"text": "温度正常。"}]}

    monkeypatch.setenv("INTERNAL_API_SECRET", INTERNAL["X-Internal-Secret"])
    monkeypatch.setattr(chat, "can_view_insight_prices", granted)
    monkeypatch.setattr(chat.InsightGenerator, "generate_insights", insights)
    response = _client().post(ROUTE, headers=INTERNAL, json={
        "query": "温度有无异常？", "allow_tenant_data_fallback": False,
        "data": [{"日期": "2024-11-05", "温度℃": 31}, {"日期": "2024-11-06", "温度℃": 43.2}],
    })
    assert response.status_code == 200
    body = response.json()
    assert body["success"] and body["answer"] == body["aiAnalysis"]
    assert "31–43.2℃" in body["answer"] and "阈值" in body["answer"]
    assert "正常" not in body["answer"] and "正常" not in body["insights"][0]["text"]
