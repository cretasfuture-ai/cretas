"""Replay the local 17-turn SSE recording. The recording is supplied outside Git."""
from __future__ import annotations

import json
import os
import re
from difflib import unified_diff
from pathlib import Path

import pytest

from tests.test_general_analysis_answer_grounding import fields
from tests.test_weimei_retest_r3b import FILM_FIELDS, FILM_PLAN, film_rows
from tests.test_weimei_retest_r4 import _clean_agg_cache, ask  # noqa: F401


IDS = ("Q01", "Q02", "Q03", "Q04", "Q05", "Q06", "Q07", "Q08", "Q09", "Q10",
       "R04", "Q11", "R05", "C04", "C05A", "C05B", "R05N")
RULE_TURNS = {"Q07", "Q10", "R04", "Q11", "R05", "C04", "R05N"}
CHANGES = {
    "Q06": [("，实施时长：**本月内**", ""), ("，实施时长：**下季度**", "")],
    "C05B": [("客流量", "作业人数"), ("，**实施时长：14天试点**", ""), ("，**实施时长：本月内**", "")],
}


@pytest.fixture(scope="module")
def recording():
    path = os.environ.get("SMARTBI_ASK_REPLAY_JSONL")
    if not path:
        pytest.skip("local SSE recording is supplied by SMARTBI_ASK_REPLAY_JSONL")
    with Path(path).open(encoding="utf-8") as handle:
        events = [json.loads(line) for line in handle if line.strip()]
    questions = {r["id"]: r for r in events if r["kind"] == "question"}
    sources = {}
    for r in events:
        if r["kind"] == "source-page":
            headers, rows = r["data"]["headers"], r["data"]["data"]
            sources.setdefault(r["uploadId"], []).extend({name: row.get(name) for name in headers} for row in rows)
    assert set(questions) == set(IDS)
    assert {key: len(rows) for key, rows in sources.items()} == {5319: 27, 5334: 27, 5335: 5, 5337: 110}
    return questions, sources


def _fixture_source(turn, source, recorded_answer):
    upload = turn["uploadId"]
    if upload in source:
        rows = source[upload]
        schema = [(name, any(isinstance(row[name], (int, float)) for row in rows),
                   name in {"周", "日期", "产品编码", "结论", "当日说明"}, name in {"周", "日期"}) for name in rows[0]]
        if turn["id"] == "R05N":
            return rows, schema, [{"intent": "no_metric", "missing": "蓝莓喷雾备注"}]
        return rows, schema, None
    if upload == 5321:
        return film_rows(), FILM_FIELDS, [FILM_PLAN]
    if upload == 5320:
        rows = [{"日期": "2026-10-01", "机台": machine, "停机原因": reason,
                 "停机分钟": stop, "实际开机分钟": run}
                for machine, reason, stop, run in [("甲机", "传送带故障", 300, 720),
                                                    ("甲机", "伺服报警", 243, 670),
                                                    ("甲机", "其他", 441, 600), ("乙机", "换线", 37, 570)]]
    elif upload == 5336:
        rows = [{"日期": "2026-10-01", "醒发分钟": 50, "温度℃": 31, "湿度%": 13.8},
                {"日期": "2026-10-02", "醒发分钟": 56.7, "温度℃": 43.2, "湿度%": 99}]
    elif upload == 5338:
        detail = re.findall(r"\*\*(\d{4}-\d{2}-\d{2})\*\* 的 \*\*(.+?)\*\* 有 \*\*(\d+) 趟\*\*", recorded_answer)
        assert len(detail) == 2
        rows = [{"日期": date, "产品": product, "平均肉温": temp, "肉温超出3到5度趟次": int(count)}
                for (date, product, count), temp in zip(detail, (6.2, 8.3))]
    elif upload == 5339:
        group = re.search(r"在 \*\*(.+?) 车间\*\*", recorded_answer)
        assert group is not None
        rows = [{"车间": group[1], "面粉未写批号趟次": 55, "面粉kg": 7000},
                {"车间": "合成乙组", "面粉未写批号趟次": 35, "面粉kg": 6000},
                {"车间": "合成丙组", "面粉未写批号趟次": 30, "面粉kg": 5000}]
        return rows, fields(rows), [{"intent": "compute", "metrics": [
            {"name": "缺失趟次", "func": "sum", "col": "面粉未写批号趟次"}]}]
    else:
        pytest.fail(f"Missing source fixture: {upload}")
    return rows, fields(rows), None


@pytest.mark.parametrize("qid", IDS)
async def test_review_recorded_turn(monkeypatch, recording, qid):
    async def no_vectors(*args, **kwargs):
        return []

    monkeypatch.setattr("smartbi.services.template_rag.cosine_topk", no_vectors)
    turns, sources = recording
    turn = turns[qid]
    previous = next(event["data"] for event in turn["events"] if event["event"] == "done")
    rows, metadata, plans = _fixture_source(turn, sources, previous["answer"])
    chunks = "".join(event["data"] for event in turn["events"] if event["event"] == "chunk")
    upload = turn["uploadId"]
    events, done, prompts, _ = await ask(monkeypatch, turn["query"], {upload: (rows, metadata)},
                                         sheet_id=str(upload), answer=chunks, plans=plans)
    assert done["success"] and not any(kind == "error" for kind, _ in events)
    computed = {
        "Q01": ("96 批", "317,273.3 kg", "2026-W41", "97.42%"),
        "Q02": ("317,273.3 kg", "97.42%"),
        "Q03": ("2026-10-07", "90.20%", "1,381 公斤"),
        "Q04": ("984 min", "传送带故障: 300 min", "伺服报警: 243 min"),
        "Q05": ("53.35 min", "31 ℃ – 43.2 ℃", "13.8% – 99%", "未提供可用的判定阈值"),
        "Q08": ("趟次: 8", "2026-10-03", "2026-10-24"),
        "C05A": ("2026-10-07", "90.20%", "1,381 公斤"),
    }
    if qid in computed:
        assert not prompts
        assert all(expected in done["answer"] for expected in computed[qid]), done["answer"]
        assert not any(claim in done["answer"] for claim in ("试点", "无异常", "稳定", "检修"))
        charts = done["charts"]
        if qid == "Q02":
            [chart] = charts
            assert chart["option"]["xAxis"]["data"] == sorted({row["日期"] for row in rows})
            assert [axis["name"] for axis in chart["option"]["yAxis"]] == ["kg", "%"]
        if qid in {"Q03", "C05A"}:
            assert {series["name"] for chart in charts for series in chart["option"]["series"]} == {
                "出成率(良品/(良品+废品+次品))", "废品kg",
            }
        if qid == "Q04":
            [chart] = charts
            assert chart["option"]["series"][0]["name"] == "停机分钟"
            assert chart["option"]["series"][0]["data"] == [984, 37]
        if qid == "Q05":
            assert {chart["option"]["yAxis"]["name"] for chart in charts} == {"min", "℃", "%"}
        if qid == "Q08":
            [chart] = charts
            assert chart["option"]["series"][0]["data"] == [3, 5]
        return
    if qid == "Q09":
        # This older recording lacked the denominator. The complete 1124C
        # rows are exercised by test_upload_operational_rollup.py.
        assert upload not in sources and not prompts
        assert done["answer"].startswith("无法按") and not done["charts"]
        return
    expected = previous["answer"]
    for old, new in CHANGES.get(qid, ()):
        assert expected.count(old) == 1, (qid, old)
        expected = expected.replace(old, new, 1)
    assert done["answer"] == expected, "".join(unified_diff(expected.splitlines(keepends=True),
                                                            done["answer"].splitlines(keepends=True)))
    if qid in RULE_TURNS:
        assert not prompts and done["source"] == previous["source"]
        if previous.get("charts"):
            assert done["charts"] == previous["charts"]
    else:
        assert len(prompts) == 1 and done["answer_corrected"]
