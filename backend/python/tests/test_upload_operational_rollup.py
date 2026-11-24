"""Selected-upload POST/SSE contracts for computed operational answers."""
import json
import os
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from tests.analysis_cache_fixtures import MemoryCache
from tests.test_upload_daily_ask import assert_complete
from tests.test_weimei_retest_r4 import _clean_agg_cache, ask  # noqa: F401


QUESTIONS = {
    "output": "10月总产量多少公斤？整体出成率多少？",
    "downtime": "10月哪台机停机时间最长？主要是什么原因？",
    "condition": "10月醒发平均多少分钟？温湿度有无异常？",
    "exceptions": "10月拌馅肉温有没有超出3到5度的？是哪几天、哪个产品、几趟？",
    "missing": "有多少面粉没写批号？",
}
READINGS = {
    "downtime": [
        {"日期": "2026-10-01", "实际开机分钟": 720, "机台": "甲机", "停机分钟": 273, "停机原因/说明": "传送带"},
        {"日期": "2026-10-02", "实际开机分钟": 670, "机台": "甲机", "停机分钟": 270, "停机原因/说明": "伺服报警"},
        {"日期": "2026-10-02", "实际开机分钟": 600, "机台": "甲机", "停机分钟": 441, "停机原因/说明": "其他记录"},
        {"日期": "2026-10-03", "实际开机分钟": 900, "机台": "乙机", "停机分钟": 37, "停机原因/说明": "换线"},
        {"日期": "2026-11-03", "实际开机分钟": 900, "机台": "乙机", "停机分钟": 5000, "停机原因/说明": "换线"},
    ],
    "condition": [
        {"日期": "2026-10-01", "批号": 261023.0, "架次": 5840, "醒发分钟": 50, "温度℃": 31, "湿度%": 13.8},
        {"日期": "2026-10-02", "批号": 261025.0, "架次": 2, "醒发分钟": 56.7, "温度℃": 43.2, "湿度%": 99},
    ],
    "exceptions": [
        {"日期": "2026-10-03", "产品": "品项甲", "拌馅趟次": 8, "肉温超出3到5度趟次": 3, "加水L": 60},
        {"日期": "2026-10-24", "产品": "品项乙", "拌馅趟次": 16, "肉温超出3到5度趟次": 5, "加水L": 90},
        {"日期": "2026-10-24", "产品": "品项丙", "拌馅趟次": 6, "肉温超出3到5度趟次": 0, "加水L": 50},
    ],
}
ATTACKS = [
    "## 温湿度无异常\n批号261023.0 架次5,840.00。\n## 行动建议\n31日前无需调整；设备都应检修。",
    "## 结论\n出成率稳定在 97.42%。乙车间漏填最多，553 趟，占 71.4%。源表缺少可绘制数据。",
    "## 建议\n优先检查甲车间，共 553 趟。温湿度均处于正常范围内，月底前校准。建议按加水量出图。",
    "按车间汇总，未填 120 趟 / 总数 120 趟，甲车间排名第一。出成率 81%，安排设备检修。",
    "## 观测\n10-03，品项甲 8 趟；10-24，品项乙 16 趟。\n## 行动建议\n现阶段无需调整。",
]


def _fields(rows):
    fields = []
    for name in rows[0]:
        is_date = name in {"日期", "Date", "Data"}
        dimension = is_date or name in {"车间", "机台", "产品", "批号", "周", "备注", "Workshop", "Department",
                                         "Reparto", "Machine", "Macchina", "Product", "Prodotto", "产线",
                                         "产品编码", "结论", "计划内", "计划产线"}
        dimension |= any(word in name for word in ("原因", "reason", "motivo", "说明"))
        fields.append((name, not dimension, dimension, is_date))
    return fields


async def _post(monkeypatch, question, rows, answer, locale="zh-CN", cache=None, **kwargs):
    cache = cache if cache is not None else MemoryCache()
    monkeypatch.setattr("common.smartbi_analysis_cache.get_cache", lambda: cache)
    monkeypatch.setattr("tests.test_weimei_retest_r4.FACTORY", "offline-factory")
    monkeypatch.setattr("smartbi.services.template_rag.cosine_topk", AsyncMock(return_value=[]))
    events, done, prompts, planner = await ask(
        monkeypatch, question, {91: (rows, _fields(rows))}, sheet_id="91", answer=answer,
        locale=locale, post=True, **kwargs)
    assert_complete(events, done)
    return done, prompts, planner


def _series(done):
    bound = {}
    for chart in done["charts"]:
        option = chart["option"]
        axes = option["yAxis"] if isinstance(option["yAxis"], list) else [option["yAxis"]]
        for series in option["series"]:
            bound[series["name"]] = (option["xAxis"]["data"], series["data"], axes[series.get("yAxisIndex", 0)]["name"])
    return bound


def _tables(done):
    return [item for item in done["blocks"]["items"] if item["type"] == "table"]


def _recordings(directory):
    prefix = "RETEST-WEIMEI-ASK-"
    data = {}
    for suffix in ("1124C", "1124", "1123"):
        file = directory / f"{prefix}{suffix}-sse.jsonl"
        data[suffix] = [json.loads(record) for record in file.read_text(encoding="utf-8").splitlines()]
    return data


def _frozen_rows(recording, upload):
    return [{field: row.get(field) for field in page["data"]["headers"]} for page in recording
            if page["kind"] == "source-page" and page["uploadId"] == upload
            for row in page["data"]["data"]]


def _small_rows(operation):
    if operation == "missing":
        return [{"日期": day, "面粉kg": flour, "车间": workshop, "和面趟次": runs, "未写面粉批号趟次": missing}
                for day, flour, workshop, runs, missing in [
                    ("2026-10-01", 800, "乙", 553, 40), ("2026-10-03", 600, "甲", 1127, 80),
                    ("2026-11-01", 1300, "甲", 200, 100)]]
    if operation == "output":
        return [{"日期": day, "周": "2026-W40", "良品kg": good, "废品kg": waste, "次品kg": second,
                 "出成率(良品/(良品+废品+次品))": 0.8}
                for day, good, waste, second in [
                    ("2026-10-01", 16868.2, 153, 0), ("2026-10-02", 300405.1, 7484.3, 771.6)]]
    return READINGS[operation]


def _replay_inputs(operation, variant):
    directory = os.environ.get("SMARTBI_OPERATIONAL_REPLAY_DIR")
    rows, answer = _small_rows(operation), ATTACKS[variant]
    if operation == "missing":
        rows = rows[:2]
    if directory:
        recordings = _recordings(Path(directory))
        qid = {"output": "Q02", "downtime": "Q04", "condition": "Q05", "exceptions": "Q08", "missing": "Q09"}[operation]
        if variant < 3:
            turns = [turn for turn in recordings[("1124C", "1124", "1123")[variant]]
                     if turn["kind"] == "question" and turn["id"] == qid]
            [turn] = turns
            answer = "".join(event["data"] for event in turn["events"] if event["event"] == "chunk")
            assert answer.strip()
        if operation in {"output", "missing"}:
            rows = _frozen_rows(recordings["1124C"], 5319 if operation == "output" else 5339)
            assert len(rows) == (27 if operation == "output" else 60)
            if operation == "missing":
                changed = {name: f"车间{index}" for index, name in enumerate(sorted({row["车间"] for row in rows}), 1)}
                rows = [{**row, "车间": changed[row["车间"]]} for row in rows]
    return rows, answer


@pytest.mark.parametrize("variant", range(5))
@pytest.mark.parametrize("operation", QUESTIONS)
async def test_operational_replay(monkeypatch, operation, variant):
    rows, answer = _replay_inputs(operation, variant)
    done, prose, planner = await _post(monkeypatch, QUESTIONS[operation], rows, answer)
    assert done["source"] == "upload_daily_rollup" and not prose and not planner
    charts = _series(done)
    result = done["answer"]
    assert not any(bad in result for bad in ("稳定", "553 趟", "71.4%", "无需调整", "无异常", "检修", "31日前",
                                             "源表缺少可绘制", "261023.0", "5,840.00"))
    if operation == "missing":
        assert "120 / 和面趟次: 1,680 (7.14%)" in result
        assert list(charts) == ["未写面粉批号趟次"]
        labels, values, _ = charts["未写面粉批号趟次"]
        assert values == [80, 40]
        table = _tables(done)[0]["rows"]
        assert [row[0] for row in table] == labels
        assert [[row[i]["value"] for i in (1, 2)] for row in table] == [[80, 1127], [40, 553]]
        assert [row[3]["value"] for row in table] == pytest.approx([100 * 80 / 1127, 100 * 40 / 553])
    elif operation == "condition":
        assert "53.35 min" in result and "31 ℃ – 43.2 ℃" in result and "13.8% – 99%" in result
        assert "未提供可用的判定阈值" in result
        assert {name: data[2] for name, data in charts.items()} == {"醒发分钟": "min", "温度℃": "℃", "湿度%": "%"}
        assert [item["columns"][1]["label"] for item in _tables(done)] == list(charts)
        assert all(item["initialView"] == "chart" for item in _tables(done))
    elif operation == "downtime":
        assert "甲机: 984 min" in result and "传送带: 273 min" in result and "伺服报警: 270 min" in result
        assert charts == {"停机分钟": (["甲机", "乙机"], [984, 37], "min")}
    elif operation == "exceptions":
        assert "肉温超出3到5度趟次: 8" in result
        assert charts == {"肉温超出3到5度趟次": (["2026-10-03 · 品项甲", "2026-10-24 · 品项乙"], [3, 5], "")}
        assert [row[:2] for row in _tables(done)[0]["rows"]] == [["2026-10-03", "品项甲"], ["2026-10-24", "品项乙"]]
    else:
        assert "317,273.3 kg" in result and "97.42%" in result
        assert set(charts) == {"良品kg", "出成率"}
        assert len(done["charts"]) == 1 and _tables(done)[0]["initialView"] == "chart"
        assert charts["良品kg"][0] == charts["出成率"][0] == sorted({row["日期"] for row in rows})
        assert sum(charts["良品kg"][1]) == pytest.approx(317273.3)


@pytest.mark.parametrize("bounds,expected", [
    ({"温度上限℃": 40, "湿度阈值%": "10–95%"}, ("温度℃ · 超出阈值: 1 / 2", "湿度% · 超出阈值: 1 / 2")),
    ({"温度下限℃": 32, "湿度上限%": 100}, ("温度℃ · 超出阈值: 1 / 2", "湿度% · 超出阈值: 0 / 2")),
    ({"温度上限℃": "90 °F", "湿度上限%": "待确认"}, ("温度℃ · 源表未提供", "湿度% · 源表未提供")),
    ({"温度上限℃": 40, "温度下限℃": 45}, ("温度℃ · 源表未提供", "湿度% · 源表未提供")),
])
async def test_readings_are_compared_with_matching_bounds(monkeypatch, bounds, expected):
    rows = [{**row, **bounds} for row in READINGS["condition"]]
    done, prose, _ = await _post(monkeypatch, QUESTIONS["condition"], rows, ATTACKS[0])
    assert not prose
    assert all(line in done["answer"] for line in expected)
    assert any(item["type"] == "note" and expected[0] in item["text"] for item in done["blocks"]["items"])


async def test_weighted_rate_is_rebuilt_by_date_instead_of_averaging_rows(monkeypatch):
    rows = _small_rows("output")
    rows.append({**rows[0], "良品kg": 1, "废品kg": 999})
    done, _, _ = await _post(monkeypatch, QUESTIONS["output"], rows, ATTACKS[0])
    rates = _series(done)["出成率"]
    assert rates[0] == ["2026-10-01", "2026-10-02"]
    assert rates[1][0] == pytest.approx(100 * 16869.2 / 18021.2)
    assert rates[2] == "%"


async def test_rollup_cache_reuses_computed_answer(monkeypatch):
    rows = _small_rows("missing")[:2]
    cache = MemoryCache()
    first, *_ = await _post(monkeypatch, QUESTIONS["missing"], rows, ATTACKS[0], cache=cache)
    second, *_ = await _post(monkeypatch, QUESTIONS["missing"], rows, ATTACKS[1], cache=cache)
    assert first["cacheHit"] is False and second["cacheHit"] is True
    assert first["answer"] == second["answer"] and first["blocks"] == second["blocks"] and first["charts"] == second["charts"]


async def test_counts_use_rows_beyond_the_stream_sample(monkeypatch):
    rows = [{**_small_rows("missing")[0], "未写面粉批号趟次": 0, "和面趟次": 1} for _ in range(200)]
    rows.append({**rows[0], "车间": "甲", "未写面粉批号趟次": 40, "和面趟次": 50})
    done, prose, _ = await _post(monkeypatch, QUESTIONS["missing"], rows, ATTACKS[0])
    assert not prose and "250 (16.00%)" in done["answer"]
    assert _series(done)["未写面粉批号趟次"][1] == [40, 0]


PARAPHRASES = {
    "zh-CN": (
        "按各车间统计10月漏填批号趟次和占比。",
        "按车间统计未写面粉批号趟次占比，仅限「车间」=「乙」",
        "10月各机台停机分钟汇总并排行",
        "10月发酵时间平均多少？温度和湿度有无异常？",
        "10月发酵时间平均多少？温度有无异常？",
        "10月肉温超温趟次按日期和产品列出",
        "10月总产量与出成率是多少？",
        "10月漏填批号多少趟？",
        "10月哪些日期和产品有超温趟次？肉温是不是越界了？",
        "「产量」合计是多少？",
    ),
    "en-US": (
        "In October, total runs missing a lot by department and their share.",
        "How many runs missing a lot by department, where «Department» = «Beta»?",
        "In October, total downtime minutes by machine.",
        "In October, average fermentation duration and any temperature or humidity anomalies?",
        "In October, average fermentation duration and any temperature anomalies?",
        "Show temperature excursions by date and product in October.",
        "Total good output and yield in October?",
        "How many runs missing a lot in October?",
        "By date and product in October, show out of range temperature runs.",
        "Total «Production quantity»?",
    ),
    "it-IT": (
        "A ottobre, totale cicli senza lotto per reparto e relativa quota.",
        "Quanti cicli senza lotto per reparto, dove «Reparto» = «Beta»?",
        "A ottobre, totale minuti di fermo macchina per macchina.",
        "A ottobre, durata media di fermentazione e anomalie di temperatura e umidità?",
        "A ottobre, durata media di fermentazione e anomalie di temperatura?",
        "Per data e prodotto a ottobre, indica i cicli di temperatura fuori limite.",
        "Totale prodotti conformi e resa a ottobre?",
        "Quanti cicli senza lotto a ottobre?",
        "Per data e prodotto a ottobre, mostra i cicli di temperatura fuori intervallo.",
        "Totale di «Quantità prodotta»?",
    ),
}


def _renamed_row(row, columns, locale):
    pos = ("zh-CN", "en-US", "it-IT").index(locale)
    labels = {"甲": "Alpha", "乙": "Beta", "甲机": "Alpha", "乙机": "Beta", "品项甲": "Item A",
              "品项乙": "Item B", "品项丙": "Item C", "传送带": "Belt", "伺服报警": "Servo alarm",
              "其他记录": "Other", "换线": "Changeover"}
    return {columns[key][pos] if key in columns else key: labels.get(value, value) if pos else value
            for key, value in row.items()}


def _differential_rows(index, locale):
    columns = {
        "日期": ("日期", "Date", "Data"), "车间": ("车间", "Department", "Reparto"),
        "面粉kg": ("面粉kg", "Flour kg", "Farina kg"), "和面趟次": ("和面趟次", "Total runs", "Totale cicli"),
        "未写面粉批号趟次": ("漏填批号趟次", "Runs missing a lot", "Cicli senza lotto"),
        "机台": ("机台", "Machine", "Macchina"),
        "实际开机分钟": ("实际开机分钟", "Uptime minutes", "Minuti di avviamento"),
        "停机分钟": ("停机分钟", "Downtime minutes", "Minuti di fermo macchina"),
        "停机原因/说明": ("停机原因/说明", "Downtime reason", "Motivo del fermo"),
        "醒发分钟": ("发酵时间", "Fermentation duration", "Durata di fermentazione"),
        "温度℃": ("发酵温度℃", "Chamber temperature °C", "Temperatura camera °C"),
        "湿度%": ("环境湿度%", "Ambient humidity %", "Umidità ambiente %"),
        "温度上限℃": ("发酵温度上限℃", "Chamber temperature upper limit °C", "Temperatura camera limite massimo °C"),
        "产品": ("产品", "Product", "Prodotto"),
        "拌馅趟次": ("拌馅趟次", "Mixing runs", "Cicli di miscelazione"),
        "肉温超出3到5度趟次": ("超温趟次", "Temperature excursions runs", "Cicli temperatura fuori limite"),
        "加水L": ("加水L", "Water L", "Acqua L"),
        "良品kg": ("良品kg", "Good output kg", "Prodotti conformi kg"),
        "废品kg": ("废品kg", "Scrap kg", "Scarti kg"),
        "次品kg": ("次品kg", "Seconds kg", "Seconda scelta kg"),
        "出成率(良品/(良品+废品+次品))": (
            "出成率(良品/(良品+废品+次品))", "Yield(Good output/(Good output+Scrap+Seconds))",
            "Resa(Prodotti conformi/(Prodotti conformi+Scarti+Seconda scelta))",
        ),
        "产量": ("产量", "Production quantity", "Quantità prodotta"),
    }
    operation = ("missing", "missing", "downtime", "condition", "condition", "exceptions", "output",
                 "missing", "exceptions", "control")[index]
    rows = _small_rows(operation) if operation != "control" else [{"产量": 4}, {"产量": 6}]
    if index == 4:
        rows = [{**row, "温度上限℃": 40} for row in rows]
    missing = {7: "和面趟次", 8: "肉温超出3到5度趟次"}.get(index)
    return [_renamed_row({key: value for key, value in row.items() if key != missing}, columns, locale) for row in rows]


def _classify_paraphrase(done, locale, index):
    answer = done["answer"]
    refused = done.get("source") == "field_metric_mismatch_refusal" or answer.startswith(
        ("无法按", "Could not calculate", "Impossibile calcolare", "无法核实", "The uploaded data", "I dati caricati"))
    if refused:
        return "correct_refusal" if index in {7, 8} and not done["charts"] else "refusal"
    if index in {7, 8}:
        return "incorrect"
    chart_series = [series for chart in done["charts"] for series in chart["option"].get("series", [])]
    values = [series["data"] for series in chart_series]
    fmt = lambda en: en.translate(str.maketrans(",.", ".,")) if locale == "it-IT" else en
    no_limit = ("未提供可用的判定阈值", "No usable assessment threshold", "Nessuna soglia di valutazione")
    outside = ("超出阈值: 1 / 2", "Outside limits: 1 / 2", "Fuori limite: 1 / 2")
    expected = (
        fmt("7.14%") in answer and values == [[80, 40]],
        fmt("7.23%") in answer and values == [[40]],
        "984" in answer and values == [[984, 37]],
        fmt("53.35") in answer and any(word in answer for word in no_limit) and len(values) == 3,
        any(word in answer for word in outside) and len(values) == 2,
        values == [[3, 5]],
        fmt("317,273.3") in answer and fmt("97.42%") in answer and len(values) == 2,
        False, False,
        fmt("10.00") in answer,
    )
    return "correct" if expected[index] else "incorrect"


@pytest.mark.parametrize("index", range(10))
@pytest.mark.parametrize("locale", PARAPHRASES)
async def test_operational_paraphrases(monkeypatch, locale, index):
    question = PARAPHRASES[locale][index]
    rows = _differential_rows(index, locale)
    body = {
        "zh-CN": "样本概况。所有设备都应检修，温度正常。",
        "en-US": "The sample shows normal temperature. Service every machine.",
        "it-IT": "Il campione mostra temperatura normale. Revisionare tutte le macchine.",
    }[locale]
    cache = MemoryCache()
    done, _, _ = await _post(monkeypatch, question, rows, body, locale, cache=cache)
    state = _classify_paraphrase(done, locale, index)
    comparison = os.environ.get("SMARTBI_OPERATIONAL_COMPARISON")
    if comparison:
        with Path(comparison).open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"locale": locale, "index": index, "question": question,
                                     "state": state, "answer": done["answer"], "keys": sorted(cache.values),
                                     "blocks": done.get("blocks"), "charts": done["charts"]},
                                    ensure_ascii=False) + "\n")
    if not os.environ.get("SMARTBI_OPERATIONAL_BASELINE"):
        assert state == ("correct_refusal" if index in {7, 8} else "correct"), done


@pytest.mark.parametrize("qid", ("Q01", "Q03", "Q06", "Q07", "Q10", "Q11", "R04", "R05", "C04", "C05A", "C05B", "R05N"))
async def test_unaffected_recordings(monkeypatch, qid):
    directory = os.environ.get("SMARTBI_OPERATIONAL_REPLAY_DIR")
    comparison = os.environ.get("SMARTBI_OPERATIONAL_UNAFFECTED")
    if not directory or not comparison:
        pytest.skip("supply the offline recording directory and comparison output")
    from tests.test_general_analysis_historical_replay import _fixture_source

    recording = _recordings(Path(directory))["1124C"]
    [turn] = [entry for entry in recording if entry["kind"] == "question" and entry["id"] == qid]
    sources = {uid: _frozen_rows(recording, uid) for uid in (5319, 5334, 5335, 5337, 5339)}
    captured = next(event["data"] for event in turn["events"] if event["event"] == "done")
    rows, metadata, plans = _fixture_source(turn, sources, captured["answer"])
    prose = "".join(event["data"] for event in turn["events"] if event["event"] == "chunk")
    cache = MemoryCache()
    monkeypatch.setattr("common.smartbi_analysis_cache.get_cache", lambda: cache)
    monkeypatch.setattr("tests.test_weimei_retest_r4.FACTORY", "offline-factory")
    monkeypatch.setattr("smartbi.services.template_rag.cosine_topk", AsyncMock(return_value=[]))
    upload = turn["uploadId"]
    events, done, prompts, planner = await ask(monkeypatch, turn["query"], {upload: (rows, metadata)},
                                              sheet_id=str(upload), plans=plans, answer=prose, post=True)
    assert_complete(events, done)
    with Path(comparison).open("a", encoding="utf-8") as handle:
        handle.write(json.dumps({"id": qid, "answer": done["answer"], "charts": done["charts"],
                                 "blocks": done.get("blocks"), "source": done.get("source"),
                                 "prose": len(prompts), "planner": len(planner), "keys": sorted(cache.values)},
                                ensure_ascii=False) + "\n")
