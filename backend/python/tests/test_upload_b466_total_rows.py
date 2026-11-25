"""B466: every calculation on an uploaded table leaves total/subtotal rows out; the answer says so."""
import pandas as pd
import pytest

from smartbi.services.row_level_qa import execute_plan, validate_plan
from smartbi.services.upload_overview import detail_frame, overview_upload_text, summary_removed_text
from tests.test_upload_r9_overview_permission import _route

DETAIL = [("甲", 5), ("乙", 7), ("丙", 11)]


def _rows(position, label="合计", extra=None):
    rows = [{"客户": name, "产品": name, "产量": qty, "日期": f"2026-10-0{i}", **(extra or {})}
            for i, (name, qty) in enumerate(DETAIL, 1)]
    total = {"客户": label, "产品": None, "产量": 23, "日期": None, **{k: None for k in (extra or {})}}
    rows.insert({"first": 0, "middle": 2, "last": 3}[position], total)
    return rows


def _run(rows, plan, question="", meta=None):
    frame = pd.DataFrame(rows)
    return execute_plan(frame, validate_plan(plan, frame), question, meta)


SUM = {"intent": "compute", "metrics": [{"name": "s", "func": "sum", "col": "产量"}]}


@pytest.mark.parametrize("position", ["first", "middle", "last"])
@pytest.mark.parametrize("label", ["合计", "总计", "汇总", "总合计", "本页小计", "Grand Total"])
def test_sum_leaves_the_total_row_out_wherever_it_stands(position, label):
    res = _run(_rows(position, label), SUM)
    assert res.rows == [[23]] and res.summary_removed == 1 and res.total_rows == 3


@pytest.mark.parametrize("position", ["first", "middle", "last"])
def test_mean_max_min_count_and_group_ignore_the_total_row(position):
    rows = _rows(position)
    for func, expected in (("mean", 23 / 3), ("max", 11), ("min", 5)):
        res = _run(rows, {"intent": "compute", "metrics": [{"name": "m", "func": func, "col": "产量"}]})
        assert res.rows[0][0] == pytest.approx(expected), func
    count = _run(rows, {"intent": "compute", "metrics": [{"name": "n", "func": "count", "col": None}]})
    assert count.rows == [[3]] and count.summary_removed == 1
    grouped = _run(rows, {"intent": "compute", "group_by": ["产品"], "metrics": [{"name": "s", "func": "sum", "col": "产量"}],
                          "include_total": True, "limit": 10})
    assert sorted(r[0] for r in grouped.rows) == ["丙", "乙", "甲"] and grouped.totals["s"] == 23


@pytest.mark.parametrize("position", ["first", "middle", "last"])
def test_filtered_sum_uses_positions_of_the_detail_rows(position):
    # The filter keeps a slice; the positions of the total row must not shift onto a detail row.
    plan = {"intent": "compute", "filters": [{"col": "产量", "op": ">=", "value": 7}],
            "metrics": [{"name": "s", "func": "sum", "col": "产量"}]}
    res = _run(_rows(position), plan)
    assert res.rows == [[18]] and res.summary_removed == 1


def test_thousand_separator_text_column_still_sums_without_the_total_row():
    rows = [{"产品": "甲", "产量": "1,200"}, {"产品": "乙", "产量": "800"}, {"产品": "合计", "产量": "2,000"}]
    res = _run(rows, SUM)
    assert res.rows == [[2000]] and res.summary_removed == 1


def test_each_group_subtotal_and_the_grand_total_are_all_left_out():
    rows = [{"产品": "甲", "产量": 5}, {"产品": "小计", "产量": 5}, {"产品": "乙", "产量": 7},
            {"产品": "小计", "产量": 7}, {"产品": "总计", "产量": 12}]
    res = _run(rows, SUM)
    assert res.rows == [[12]] and res.summary_removed == 3 and res.total_rows == 2


def test_asking_for_the_total_row_itself_returns_it_unfiltered():
    plan = {"intent": "compute", "filters": [{"col": "客户", "op": "==", "value": "合计"}],
            "metrics": [{"name": "s", "func": "sum", "col": "产量"}]}
    res = _run(_rows("last"), plan)
    assert res.rows == [[23]] and res.summary_removed == 0 and res.matched_rows == 1


def test_row_listing_keeps_the_total_row_and_counts_it():
    plan = {"intent": "compute", "filters": [], "columns": ["客户", "产量"], "limit": 10}
    res = _run(_rows("last"), plan)
    assert len(res.rows) == 4 and res.summary_in_rows == 1 and res.summary_removed == 0


def test_table_with_only_total_rows_has_no_detail_instead_of_zero():
    res = _run([{"产品": "合计", "产量": 9}], SUM)
    assert res.mode == "no_detail" and res.summary_removed == 1 and res.rows == []


def test_table_without_total_rows_is_the_same_object_and_result():
    frame = pd.DataFrame([{"产品": "甲", "产量": 5}, {"产品": "乙", "产量": 7}])
    detail, removed = detail_frame(frame, None)
    assert detail is frame and removed == 0
    assert _run(frame.to_dict("records"), SUM).summary_removed == 0


def test_ambiguous_product_named_like_a_total_follows_the_shared_label_list():
    # A product literally called 总计 is indistinguishable from a total row: same口径 as the overview.
    rows = [{"产品": "总计", "产量": 4}, {"产品": "乙", "产量": 7}]
    assert _run(rows, SUM).rows == [[7]]
    assert "产量：合计 7" in overview_upload_text(pd.DataFrame(rows), None, "zh-CN")


def test_same_sentence_for_overview_and_calculation_in_three_languages():
    rows = [{"产品": "甲", "产量": 5}, {"产品": "合计", "产量": 5}]
    for locale in ("zh-CN", "en-US", "it-IT"):
        assert summary_removed_text(1, locale) in overview_upload_text(pd.DataFrame(rows), None, locale)
    assert len({summary_removed_text(1, locale) for locale in ("zh-CN", "en-US", "it-IT")}) == 3


def test_field_definitions_without_a_column_name_do_not_break_the_calculation():
    res = _run(_rows("last"), SUM, meta=[{"standard_name": "x"}])
    assert res.rows == [[23]] and res.summary_removed == 1


def test_restricted_projection_keeps_positions_of_the_original_table():
    frame = pd.DataFrame(_rows("middle"))
    projected = frame[["产量"]].copy()
    projected.attrs["summary_positions"] = (2,)
    detail, removed = detail_frame(projected, None)
    assert removed == 1 and detail["产量"].tolist() == [5, 7, 11]
    assert detail.attrs["summary_positions"] == () and detail.attrs["summary_removed"] == 1


# ---- real routes: JSON and SSE ----
@pytest.mark.parametrize("stream", [False, True], ids=["json", "sse"])
async def test_route_sum_leaves_out_total_row_and_says_so(monkeypatch, stream):
    plan = {**SUM, "publish": "exact"}
    answer, _, _ = await _route(monkeypatch, "产量一共多少", _rows("middle"), plan, granted=True, stream=stream)
    assert "23" in answer and "46" not in answer, answer
    assert summary_removed_text(1, "zh-CN") in answer, answer


@pytest.mark.parametrize("stream", [False, True], ids=["json", "sse"])
async def test_route_table_of_total_rows_only_says_no_detail(monkeypatch, stream):
    answer, _, _ = await _route(monkeypatch, "产量一共多少", [{"产品": "合计", "产量": 9}], SUM,
                                granted=True, stream=stream)
    assert "没有明细行" in answer and "= 0" not in answer, answer


@pytest.mark.parametrize("stream", [False, True], ids=["json", "sse"])
async def test_route_restricted_caller_never_gets_a_sum_that_includes_the_total_row(monkeypatch, stream):
    # Bare numbers are refused for a caller without price access (existing contract); the total row must not leak in.
    answer, _, _ = await _route(monkeypatch, "产量一共多少", _rows("middle"), {**SUM, "publish": "exact"},
                                granted=False, stream=stream)
    assert "46" not in answer, answer


# ---- every other calculation entry ----
def test_daily_source_batch_question_leaves_the_total_row_out_and_says_so():
    import asyncio

    from smartbi.services.row_level_qa import answer_row_level

    rows = [{"日期": "2026-10-01", "批次数": 2, "总产量kg": 100}, {"日期": "2026-10-02", "批次数": 3, "总产量kg": 150},
            {"日期": "合计", "批次数": 5, "总产量kg": 250}]
    out = asyncio.run(answer_row_level("一共生产了多少批，总产量是多少公斤？", pd.DataFrame(rows), ["日期"],
                                       lambda *_: ""))
    assert "共生产 5 批" in out.text and "10" not in out.text.split("批")[0], out.text
    assert summary_removed_text(1, "zh-CN") in out.text


def test_aggregate_entry_leaves_the_total_row_out_and_says_so():
    from smartbi.services.upload_daily_ask import answer_upload_aggregate

    rows = [{"日期": "2026-10-01", "产量kg": 5}, {"日期": "2026-10-02", "产量kg": 7},
            {"日期": "合计", "产量kg": 12}]
    out = answer_upload_aggregate("「产量kg」合计多少？", pd.DataFrame(rows), None, "zh-CN")
    text = (out.answer or out.text) + str(out.blocks)
    assert "12.00 kg" in text and "24" not in text, text
    assert summary_removed_text(1, "zh-CN") in text


def test_narrative_path_notes_tell_the_model_what_was_left_out():
    from smartbi.services.row_level_qa import render_block

    res = _run(_rows("last"), SUM)
    assert summary_removed_text(1, "zh-CN") in render_block("产量一共多少", res)
    listing = _run(_rows("last"), {"intent": "compute", "filters": [], "columns": ["客户", "产量"], "limit": 10})
    assert "合计/小计行" in render_block("列出来", listing)


def test_chart_detail_filter_and_cache_versions():
    from smartbi.services import answer_blocks, upload_daily_ask
    from smartbi.services.insights.chart_facts import detail_label

    assert not any(detail_label(x) for x in ("合计", "汇总", "总合计", "小计")) and detail_label("甲")
    assert answer_blocks.DETERMINISTIC_CACHE_VERSION == "deterministic-v7"
    assert upload_daily_ask._ROLLUP_CACHE_VERSION == "upload-rollup-r11-review-v3"


async def test_binding_path_of_a_planned_calculation_says_how_many_total_rows_were_left_out():
    from smartbi.services.row_level_qa import RowLevelOutcome
    from smartbi.services.upload_answer_binding import bind_upload_answer

    frame = pd.DataFrame(_rows("last"))
    plan = validate_plan(SUM, frame)
    res = execute_plan(frame, plan, "")
    outcome = RowLevelOutcome("computed", plan=plan, result=res, facts=res.facts, exact_plan=True)
    for locale in ("zh-CN", "en-US", "it-IT"):
        bound = await bind_upload_answer(outcome, "q", locale, None, timeout=1)
        assert summary_removed_text(1, locale) in bound.text and "23" in bound.text, bound.text


def test_old_bound_result_cache_key_is_gone_everywhere():
    import inspect

    from smartbi.api import chat

    source = inspect.getsource(chat)
    assert "upload-bound-result-v5" not in source and source.count("upload-bound-result-v6") == 4
