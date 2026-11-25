"""Server-side overview: description questions are answered from this turn's facts, never refused."""

import pandas as pd
import pytest

from smartbi.services.upload_overview import overview_upload_text
from tests.test_upload_daily_ask import assert_complete, post

ROWS = [
    {"日期": "2026-10-01", "产品": "甲", "产量kg": 10, "备注": "a"},
    {"日期": "2026-10-03", "产品": "乙", "产量kg": 32.5, "备注": None},
    {"日期": "2026-10-02", "产品": "甲", "产量kg": 7, "备注": "c"},
]


@pytest.mark.parametrize("locale,rows_text,range_text,total_text,missing_text", [
    ("zh-CN", "数据表共 3 行、4 列", "2026-10-01 至 2026-10-03", "合计 49.50 kg", "缺失行数：备注 1"),
    ("en-US", "The table has 3 rows and 4 columns", "2026-10-01 to 2026-10-03", "total 49.50 kg", "missing values: 备注 1"),
    ("it-IT", "La tabella ha 3 righe e 4 colonne", "da 2026-10-01 a 2026-10-03", "totale 49,50 kg", "mancanti: 备注 1"),
])
def test_overview_states_rows_dates_totals_and_missing(locale, rows_text, range_text, total_text, missing_text):
    text = overview_upload_text(pd.DataFrame(ROWS), None, locale)
    assert rows_text in text and range_text in text and total_text in text and missing_text in text
    assert "最小 7" in text or "min 7" in text or "minimo 7" in text


def test_overview_has_nothing_to_say_without_a_frame():
    assert overview_upload_text(pd.DataFrame(), None, "zh-CN") is None
    assert overview_upload_text(None, None, "zh-CN") is None


async def test_description_question_is_answered_by_the_server_not_refused_and_not_written_by_the_model(monkeypatch):
    events, done, prompts, _ = await post(monkeypatch, "请概述源表记录。", ROWS, answer="The model wrote this.")
    assert_complete(events, done)
    assert not prompts and not done.get("incompleteReason")
    assert done["source"] == "upload_bound_facts"
    assert "数据表共 3 行" in done["answer"] and "49.50 kg" in done["answer"]
    assert "The model wrote this" not in done["answer"]


async def test_failed_planner_is_refused_not_answered_with_free_prose(monkeypatch):
    events, done, prompts, _ = await post(
        monkeypatch, "请概述源表记录。", ROWS, answer="The model wrote this.", plans=[{"intent": "garbage"}],
    )
    assert not prompts
    assert done.get("incompleteReason") == "no_usable_plan"
    assert "The model wrote this" not in done["answer"]
