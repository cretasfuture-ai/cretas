import pandas as pd
import pytest

from smartbi.api.chat import _build_charts_for_query
from smartbi.services.question_chart import build_question_chart, meaningful_chart_category


def test_auto_chart_uses_the_next_meaningful_column_and_preserves_values():
    rows = [
        {"单位": "kg", "地区": "园区", "产品": "A01", "产量": 10},
        {"单位": "g", "地区": "园区", "产品": "B01", "产量": 20},
        {"单位": "t", "地区": "园区", "产品": "C01", "产量": 30},
    ]
    chart = _build_charts_for_query("产量对比", pd.DataFrame(rows), rows)[0]["option"]
    assert chart["xAxis"]["data"] == ["A01", "B01", "C01"]
    assert chart["series"][0]["data"] == [10, 20, 30]


@pytest.mark.parametrize("query", ["产量趋势", "产量对比", "产量占比", "看看产量"])
def test_auto_chart_has_no_dimension_when_columns_are_units_or_constant(query):
    rows = [
        {"计量单位": "kg", "地区": "园区", "产量": 10},
        {"计量单位": "g", "地区": " 园区 ", "产量": 20},
        {"计量单位": "t", "地区": None, "产量": 30},
    ]
    assert _build_charts_for_query(query, pd.DataFrame(rows), rows) == []


def test_eligible_date_is_checked_again_after_daily_override():
    rows = [
        {"产品": "A01", "日期": "2026-10-01", "产量": 10},
        {"产品": "B01", "日期": "2026-10-01", "产量": 20},
    ]
    chart = _build_charts_for_query("每日产量", pd.DataFrame(rows), rows)[0]["option"]
    assert chart["xAxis"]["data"] == ["A01", "B01"]


def test_top_n_picker_rejects_units_despite_distinct_labels():
    assert not meaningful_chart_category("Unit of measure", ["kg", "g", "t"])
    assert not meaningful_chart_category("产品", ["", None, "A01", " A01 ", float("nan")])
    assert meaningful_chart_category("单位名称", ["甲公司", "乙公司"])
    assert meaningful_chart_category("产品", ["A01", "B01"])


def test_varying_rows_outside_rendered_sample_do_not_make_a_chart_meaningful():
    rows = [{"地区": "园区", "产量": i} for i in range(50)] + [{"地区": "仓库", "产量": 50}]
    assert _build_charts_for_query("产量对比", pd.DataFrame(rows), rows) == []


def test_grouped_chart_does_not_choose_a_product_unit_as_product_dimension():
    frame = pd.DataFrame({"产品单位": ["kg", "g"], "产品": ["A01", "B01"], "销售金额": [10, 20]})
    chart = build_question_chart("哪个产品销售金额最高", frame)
    assert chart["question_chart"]["dimension"] == "产品"
    assert chart["option"]["xAxis"]["data"] == ["B01", "A01"]
