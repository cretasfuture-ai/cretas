"""B466 返修：合计行只在一处认、一处剔，所有计算入口只拿明细视图。"""
import ast
import pathlib

import pandas as pd
import pytest

from smartbi.services.insights.chart_facts import is_summary_label
from smartbi.services.upload_summary_rows import detail_view, names_summary_label, summary_note_text
from tests.test_upload_r9_overview_permission import _route

ST = pytest.mark.parametrize("stream", [False, True])
SALES = [{"日期": "2026-10-01", "产品": "甲", "销售额": 100, "产量kg": 10},
         {"日期": "2026-10-02", "产品": "乙", "销售额": 300, "产量kg": 30},
         {"日期": None, "产品": "合计", "销售额": 400, "产量kg": 40}]
SUM = [{"name": "x", "func": "sum", "col": "产量"}]


@ST
async def test_product_share_route_leaves_the_total_row_out(monkeypatch, stream):
    answer, _, _ = await _route(monkeypatch, "各产品销售额占比", SALES, {"intent": "none"}, granted=True, stream=stream)
    assert "75" in answer and "25" in answer and "50.0%" not in answer and "合计占" not in answer
    assert "1 行合计/小计行，已不计入统计" in answer


@ST
async def test_sorted_listing_never_ranks_the_total_row_first(monkeypatch, stream):
    plan = {"intent": "compute", "filters": [], "columns": ["产品", "产量kg"], "sort_by": "产量kg",
            "descending": True, "limit": 1, "publish": "exact"}
    answer, _, _ = await _route(monkeypatch, "哪个产品产量最高", SALES, plan, granted=True, stream=stream)
    assert "乙" in answer and "产品: 合计" not in answer
    assert "1 行合计/小计行，已不计入统计" in answer


@ST
async def test_not_equal_filter_does_not_exempt_the_total_rows(monkeypatch, stream):
    rows = [{"产品": "甲", "产量": 5}, {"产品": "小计", "产量": 5}, {"产品": "乙", "产量": 7},
            {"产品": "小计", "产量": 7}, {"产品": "合计", "产量": 12}]
    plan = {"intent": "compute", "filters": [{"col": "产品", "op": "!=", "value": "合计"}], "metrics": SUM, "publish": "exact"}
    answer, _, _ = await _route(monkeypatch, "不含合计行，产量一共多少", rows, plan, granted=True, stream=stream)
    assert "12" in answer and "24" not in answer and "3 行合计/小计行，已不计入统计" in answer


@ST
@pytest.mark.parametrize("label", ["合 计", "本页小计", "总合计"])
async def test_planner_daily_route_uses_detail_rows(monkeypatch, stream, label):
    rows = [{"日期": "2026-10-01", "产品": "甲", "产量kg": 10}, {"日期": "2026-10-01", "产品": "乙", "产量kg": 20},
            {"日期": "2026-10-01", "产品": label, "产量kg": 30}, {"日期": "2026-10-02", "产品": "甲", "产量kg": 40}]
    plan = {"intent": "compute", "daily": {"metric": "产量kg", "stat": ["max"], "bucket": "none", "filters": []}}
    answer, _, _ = await _route(monkeypatch, "哪天产量kg最高", rows, plan, granted=True, stream=stream)
    assert "60" not in answer and "40" in answer and "1 行合计/小计行，已不计入统计" in answer


@ST
@pytest.mark.parametrize("label", ["合计（元）", "共计", "Totale generale", "合計", "Sub-total", "总额", "小结"])
async def test_every_spelling_is_left_out_by_the_planner(monkeypatch, stream, label):
    rows = [{"产品": "甲", "产量": 5}, {"产品": "乙", "产量": 7}, {"产品": label, "产量": 12}]
    plan = {"intent": "compute", "filters": [], "metrics": SUM, "publish": "exact"}
    answer, _, _ = await _route(monkeypatch, "产量一共多少", rows, plan, granted=True, stream=stream)
    assert "24" not in answer and "12" in answer and "已不计入统计" in answer


@ST
@pytest.mark.parametrize("name", ["甲小计", "A车间小计"])
async def test_named_subtotal_is_left_out_only_when_numbers_add_up(monkeypatch, stream, name):
    rows = [{"产品": "甲1", "产量": 5}, {"产品": "甲2", "产量": 7}, {"产品": name, "产量": 12}]
    plan = {"intent": "compute", "filters": [], "metrics": SUM, "publish": "exact"}
    answer, _, _ = await _route(monkeypatch, "产量一共多少", rows, plan, granted=True, stream=stream)
    assert "24" not in answer and "已不计入统计" in answer


def test_named_total_label_that_is_just_a_product_stays():
    frame = pd.DataFrame([{"产品": "甲", "产量": 5}, {"产品": "合计面粉", "产量": 9}, {"产品": "乙小计", "产量": 1}])
    view = detail_view(frame)
    assert view.removed == 0 and len(view.frame) == 3


def test_blank_label_row_that_equals_the_sum_of_the_others_is_removed():
    frame = pd.DataFrame([{"产品": "甲", "产量": 5}, {"产品": "乙", "产量": 7}, {"产品": None, "产量": 12}])
    view = detail_view(frame)
    assert view.removed == 1 and view.frame["产量"].tolist() == [5, 7]


def test_blank_label_row_with_other_numbers_stays():
    frame = pd.DataFrame([{"产品": "甲", "产量": 5}, {"产品": "乙", "产量": 7}, {"产品": None, "产量": 3}])
    assert detail_view(frame).removed == 0


def test_whole_column_of_summary_values_is_not_stripped_empty():
    frame = pd.DataFrame([{"口径": "汇总", "产品": "甲", "产量": 5}, {"口径": "汇总", "产品": "乙", "产量": 7}])
    view = detail_view(frame)
    assert view.removed == 0 and len(view.frame) == 2


def test_a_column_that_cannot_be_classified_still_strips_by_label_and_never_skips_silently():
    frame = pd.DataFrame([[1, 5], [2, 7], ["合计", 12]], columns=["", "产量"])
    view = detail_view(frame)
    assert view.removed == 1 and view.suspected


def test_half_of_the_column_total_is_reported_as_possible_total_row():
    frame = pd.DataFrame([{"产品": "甲", "产量": 5}, {"产品": "乙", "产量": 7}, {"产品": "丙", "产量": 12}])
    view = detail_view(frame)
    assert view.removed == 0 and view.suspected
    assert "表中可能有合计行，未剔除" in summary_note_text(0, True, "zh-CN")


def test_detail_view_is_idempotent_and_marks_its_frame():
    frame = pd.DataFrame([{"产品": "甲", "产量": 5}, {"产品": "乙", "产量": 7}, {"产品": "合计", "产量": 12}])
    first = detail_view(frame)
    second = detail_view(first.frame)
    assert first.removed == 1 and second.removed == 0 and second.frame is first.frame


def test_note_has_a_subject_and_singular_forms():
    assert summary_note_text(1, False, "en-US").startswith("The table has 1 total/subtotal row,")
    assert summary_note_text(2, False, "en-US").startswith("The table has 2 total/subtotal rows,")
    assert "1 riga di totale/subtotale, esclusa" in summary_note_text(1, False, "it-IT")
    assert "2 righe di totale/subtotale, escluse" in summary_note_text(2, False, "it-IT")
    assert summary_note_text(1, False, "zh-CN").startswith("表中有 1 行")


@pytest.mark.parametrize("op,expected", [("==", True), ("in", True), ("contains", True), ("!=", False), ("not in", False), (">", False)])
def test_only_positive_operators_ask_for_the_total_row(op, expected):
    assert names_summary_label([{"col": "产品", "op": op, "value": "合计"}]) is expected


def test_meta_labels_of_the_polars_backend_are_a_subset_of_the_shared_list():
    from smartbi.services.materialized_analytics.compute.polars_backend import _META_LABELS

    assert [label for label in _META_LABELS if not is_summary_label(label)] == []


_ENTRIES = {
    "smartbi/services/row_level_qa.py": {"execute_plan", "answer_row_level"},
    "smartbi/services/upload_daily_ask.py": {"answer_daily_plan", "answer_upload_aggregate", "cached_upload_aggregate"},
    "smartbi/services/upload_answer_binding.py": {"bind_upload_product_share"},
    "smartbi/services/upload_overview.py": {"overview_upload_text"},
}


def test_every_calculation_entry_asks_detail_view_before_computing():
    root = pathlib.Path(__file__).resolve().parents[1]
    missing = []
    for path, names in _ENTRIES.items():
        tree = ast.parse((root / path).read_text(encoding="utf-8"))
        found = {}
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in names:
                found[node.name] = any(
                    isinstance(call, ast.Call) and getattr(call.func, "id", getattr(call.func, "attr", "")) in {"detail_view", "detail_frame"}
                    for call in ast.walk(node))
        missing += [f"{path}:{name}" for name in names if not found.get(name)]
    assert missing == []


def test_no_second_label_table_in_the_daily_ask_or_polars_backend_of_chart_filters():
    root = pathlib.Path(__file__).resolve().parents[1]
    text = (root / "smartbi/services/upload_daily_ask.py").read_text(encoding="utf-8")
    assert "_SUMMARY_LABELS" not in text and "_META_LABELS" not in text


def test_group_subtotals_are_removed_by_the_segment_above_not_by_the_whole_table():
    frame = pd.DataFrame([{"产品": "甲1", "产量": 5}, {"产品": "甲2", "产量": 7}, {"产品": "甲小计", "产量": 12},
                          {"产品": "乙1", "产量": 3}, {"产品": "乙小计", "产量": 3}])
    view = detail_view(frame)
    assert view.removed == 2 and view.frame["产量"].tolist() == [5, 7, 3]
