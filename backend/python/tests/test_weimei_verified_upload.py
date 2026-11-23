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
    rows = [{"日期": date, "批次数": batches, "良品kg": good, "废品kg": waste, "次品kg": 0}
            for date, batches, good, waste in [("2026-10-04", 5, 190, 10), ("2026-10-05", 7, 900, 100),
                                               ("2026-10-06", 8, 0, 50), ("2026-11-02", 99, 900, 0)]]
    _, done, prompts, planner_calls = await ask(
        monkeypatch, "10月一共生产了多少批？总产量多少？", {5319: (rows, fields(rows))}, sheet_id="5319",
        answer="周均 6.67 批，最高单周 8 批。",
    )
    assert not prompts and not planner_calls
    assert "20 批" in done["answer"] and "1,090 kg" in done["answer"]
    assert "ISO 周平均 10 批" in done["answer"] and "最高单周 15 批（2026-W41）" in done["answer"]
    assert "87.20%" in done["answer"]


async def test_group_share_is_computed_from_group_52_and_total_133(monkeypatch):
    _, done, prompts, _ = await ask(
        monkeypatch, FILM_Q, {5321: (film_rows(), FILM_FIELDS)}, sheet_id="5321", plans=[FILM_PLAN],
        answer="FIL20-C 用量位居榜首，为 52 卷。鉴于 FIL20-C 用量占全月 133 卷中的近一半，建议关注库存。",
    )
    assert prompts and "39.1%" in done["answer"] and "近一半" not in done["answer"]
    assert "52 卷" in done["answer"] and "133 卷" in done["answer"]


async def test_judgment_and_invented_thresholds_are_removed_without_source_limits(monkeypatch):
    rows = [{"日期": "2026-10-01", "平均醒发分钟": 53.35, "温度℃": 43.2, "湿度%": 99}]
    _, done, _, _ = await ask(
        monkeypatch, "10月醒发平均多少分钟？温湿度有无异常？", {5336: (rows, fields(rows))}, sheet_id="5336",
        answer="醒发平均 53.35 分钟；温湿度存在显著异常，温度最高 43.2℃，湿度最高 99%。"
               "表明部分批次严重偏离标准区间。\n\n## 行动建议\n- 筛查温度 <35℃ 或 >40℃、湿度 <60% 或 >90%。",
    )
    assert "53.35" in done["answer"] and "43.2℃" in done["answer"] and "99%" in done["answer"]
    assert "源表没有该指标的阈值" in done["answer"]
    assert not any(claim in done["answer"] for claim in ("显著异常", "偏离标准", "35℃", "40℃", "60%", "90%"))
