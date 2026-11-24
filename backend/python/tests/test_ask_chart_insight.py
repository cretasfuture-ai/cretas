"""Ask chart regressions using the F006 source shape and recorded margins."""

from decimal import Decimal

import pandas as pd
import pytest

from smartbi.api.chat import _build_charts_for_query
from tests.test_upload_daily_ask import assert_complete, post, source_rows  # noqa: F401


QUESTION = "按产品ID分组，各产品产量合计是多少？"


async def test_grouped_total_uses_full_upload_in_the_post_sse_chart(monkeypatch, source_rows):
    events, done, prompts, planner = await post(monkeypatch, QUESTION, source_rows)
    assert_complete(events, done)
    assert not prompts and not planner
    assert done["source"] == "upload_daily_rollup"

    expected = {}
    for row in source_rows:
        code = row["产品ID"]
        expected[code] = expected.get(code, Decimal(0)) + Decimal(str(row["产量"]))
    assert expected == {"A01": Decimal("11880"), "B01": Decimal("10216.8"), "C01": Decimal("13543.2")}
    [chart] = done["charts"]
    assert chart["type"] == "bar"
    option = chart["option"]
    [production] = option["series"]
    assert production["name"] == "产量"
    assert option["yAxis"]["name"] == "kg"
    assert option["xAxis"]["data"] == list(expected)
    assert production["data"] == [float(value) for value in expected.values()]
    for code, value in expected.items():
        assert f"{code}: {value:,.2f} kg" in done["answer"]


@pytest.mark.parametrize("metric", ["良品率", "平均单价"])
async def test_grouped_total_for_a_nonadditive_metric_has_no_sample_chart(monkeypatch, source_rows, metric):
    for index, row in enumerate(source_rows):
        row[metric] = 50 + (index * 7) % 37
    query = f"按产品ID分组，各产品{metric}合计是多少？"
    events, done, _, _ = await post(monkeypatch, query, source_rows, answer="这一指标不能直接合计。")
    assert_complete(events, done)
    assert done["charts"] == []


@pytest.mark.parametrize("locale,caption", [("zh-CN", "均值"), ("en-US", "Average"), ("it-IT", "Media")])
def test_detail_chart_retains_row_values_and_only_primary_average(source_rows, locale, caption):
    rows = [{"产品ID": row["产品ID"], "产量(kg)": row["产量"], "良品数": 60 + (i * 7) % 37}
            for i, row in enumerate(source_rows)]
    [chart] = _build_charts_for_query("逐行查看明细", pd.DataFrame(rows), rows, locale=locale)
    option = chart["option"]
    [primary, secondary] = option["series"]
    assert option["xAxis"]["data"] == [row["产品ID"] for row in rows[:50]]
    assert primary["data"] == [row["产量(kg)"] for row in rows[:50]]
    assert secondary["data"] == [row["良品数"] for row in rows[:50]]
    [mean] = primary["markLine"]["data"]
    assert mean == {"yAxis": pytest.approx(sum(primary["data"]) / len(primary["data"])),
                    "name": caption, "label": {"show": False}}
    assert "markLine" not in secondary
    average = f"{sum(primary['data']) / len(primary['data']):.2f}".rstrip("0").rstrip(".")
    assert option["title"]["subtext"] == f"产量(kg) · {caption} {average.replace('.', ',') if locale == 'it-IT' else average}"
    assert primary["markPoint"]["data"]
    assert not any(item["label"]["show"] for item in option["series"])
