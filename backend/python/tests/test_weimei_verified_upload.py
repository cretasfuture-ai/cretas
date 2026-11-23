"""Ensure uploaded-table findings use the full source and reach the customer SSE route."""

from unittest.mock import AsyncMock

import pytest

from tests.test_general_analysis_answer_grounding import fields
from tests.test_weimei_retest_r3b import FILM_FIELDS, FILM_PLAN, FILM_Q, film_rows
from tests.test_weimei_retest_r4 import _clean_agg_cache, ask  # noqa: F401


@pytest.fixture(autouse=True)
def no_remote_templates(monkeypatch):
    monkeypatch.setattr("smartbi.services.template_rag.cosine_topk", AsyncMock(return_value=[]))


async def test_daily_minimum_and_companion_come_from_same_full_source_row(monkeypatch):
    rows = [{"日期": f"2026-10-{day:02}", "出成率(良品/投入)": rate, "废品kg": waste}
            for day, rate, waste in [(1, .991, 15), (7, .902, 1381), (9, .961, 3)]]
    events, done, prompts, planner_calls = await ask(
        monkeypatch, "10月哪天出成率最低？当天废品多少公斤？", {5319: (rows, fields(rows))},
        sheet_id="5319", answer="10-01 废品 15 kg。", complete=False,
    )
    assert not prompts and not planner_calls
    assert not done.get("incomplete") and done["source"] == "row_level_text"
    assert "2026-10-07" in done["answer"] and "90.20%" in done["answer"] and "1,381" in done["answer"]
    assert not any("10-01" in payload for kind, payload in events if kind == "chunk")


async def test_incomplete_upload_narrative_never_reaches_chunk_or_answer(monkeypatch):
    rows = [{"日期": "2026-10-01", "良品kg": 570}]
    events, done, prompts, _ = await ask(
        monkeypatch, "良品重量的变化原因是什么？", {5319: (rows, fields(rows))}, sheet_id="5319",
        answer="根据样本猜测共 999999 kg。", complete=False,
    )
    assert len(prompts) == 1 and done["incomplete"] and "未能生成完整答复" in done["answer"]
    assert "999999" not in done["answer"]
    assert all("999999" not in payload for kind, payload in events if kind == "chunk")


async def test_batch_summary_uses_iso_week_totals_and_weighted_rates(monkeypatch):
    rows = [{"日期": date, "批次数": batches, "良品kg": good, "废品kg": waste, "次品kg": 0,
             "出成率(良品/(良品+废品+次品))": good / (good + waste)}
            for date, batches, good, waste in [("2026-10-04", 5, 190, 10), ("2026-10-05", 7, 900, 100),
                                               ("2026-10-06", 8, 0, 50), ("2026-11-02", 99, 900, 0)]]
    _, done, prompts, planner_calls = await ask(
        monkeypatch, "10月一共生产了多少批？总产量多少？", {5319: (rows, fields(rows))}, sheet_id="5319",
        answer="周均 6.67 批，最高单周 8 批。",
    )
    assert not prompts and not planner_calls
    assert "20 批" in done["answer"] and "1,090 kg" in done["answer"]
    assert "ISO 周平均 10 批" in done["answer"] and "最高单周 15 批（2026-W41）" in done["answer"]
    assert "87.20%" in done["answer"] and "跨月周可能不完整" in done["answer"]


async def test_batch_summary_respects_total_output_and_input_based_rate(monkeypatch):
    rows = [{"日期": "2026-10-05", "批次数": 4, "总产量kg": 95, "良品kg": 90,
             "废品kg": 5, "次品kg": 0, "投入kg": 100, "出成率(良品/投入)": 0.9}]
    _, done, prompts, _ = await ask(
        monkeypatch, "10月共生产多少批？总产量多少？",
        {5319: (rows, fields(rows))}, sheet_id="5319",
    )
    assert not prompts and "总产量合计 95 kg" in done["answer"] and "90.00%" in done["answer"]


@pytest.mark.parametrize("wording", ["近一半", "大约一半", "超过一半", "近五成"])
async def test_group_share_is_computed_from_group_52_and_total_133(monkeypatch, wording):
    _, done, prompts, _ = await ask(
        monkeypatch, FILM_Q, {5321: (film_rows(), FILM_FIELDS)}, sheet_id="5321", plans=[FILM_PLAN],
        answer=f"FIL20-C 用量位居榜首，为 52 卷。鉴于 FIL20-C 用量占全月 133 卷中的{wording}，建议关注库存。",
    )
    assert prompts and "卷中的39.1%" in done["answer"] and wording not in done["answer"]
    assert "52 卷" in done["answer"] and "133 卷" in done["answer"]


async def test_share_requires_the_executed_group_and_whole_table_denominator(monkeypatch):
    _, done, _, _ = await ask(
        monkeypatch, FILM_Q, {5321: (film_rows(), FILM_FIELDS)}, sheet_id="5321", plans=[FILM_PLAN],
        answer="FIL20-C 用量为 52 卷，占全月 133 卷的不超过一半。"
               "FIL20-C 占 FIL 系列的近一半。FIL20-C 占近半年总用量的 39.1%。",
    )
    assert "占全月 133 卷的39.1%" in done["answer"]
    assert "占 FIL 系列的近一半" in done["answer"] and "近半年总用量" in done["answer"]


async def test_judgment_and_invented_thresholds_are_removed_without_source_limits(monkeypatch):
    rows = [{"日期": "2026-10-01", "平均醒发分钟": 53.35, "温度℃": 43.2, "湿度%": 99}]
    events, done, _, _ = await ask(
        monkeypatch, "10月醒发平均多少分钟？温湿度有无异常？", {5336: (rows, fields(rows))}, sheet_id="5336",
        answer="醒发平均 53.35 分钟；温湿度存在显著异常，温度最高 43.2℃，湿度最高 99%。"
               "表明部分批次严重偏离标准区间。\n醒发平均仍为 53.35 分钟，建议温度控制在 35～40℃。"
               "\n湿度超过 90% 的有 1 天。\n\n## 行动建议\n- 筛查温度 <35℃ 或 >40℃、湿度 <60% 或 >90%，核对日期。",
    )
    assert "53.35" in done["answer"] and "43.2℃" in done["answer"] and "99%" in done["answer"]
    assert "源表没有该指标的阈值" in done["answer"]
    assert "醒发平均仍为 53.35 分钟" in done["answer"] and "湿度超过 90% 的有 1 天" in done["answer"]
    assert "核对日期" in done["answer"]
    assert not any(claim in done["answer"] for claim in ("显著异常", "偏离标准", "35℃", "40℃", "60%", ">90%"))
    assert "".join(text for kind, text in events if kind == "chunk") == done["answer"]


async def test_source_bound_for_duration_does_not_authorize_temperature_limit(monkeypatch):
    rows = [{"日期": "2026-10-03", "醒发分钟": 53.35, "醒发分钟标准": 60, "温度℃": 43.2}]
    _, done, _, _ = await ask(
        monkeypatch, "请说明醒发时长和温度表现", {5336: (rows, fields(rows))}, sheet_id="5336",
        answer="醒发分钟符合标准，温度没有问题。源表缺少温度阈值，建议温度控制在 35 到 40℃。"
               "温度常规区间为 35℃～40℃。\n## 行动建议\n- 温度严重异常，筛查温度 >=40℃。",
    )
    assert "醒发分钟符合标准" in done["answer"]
    assert all(text not in done["answer"] for text in ("没有问题", "35 到 40", "35℃～40℃", "严重异常", ">=40℃"))
