"""The production POST/SSE contract for deterministic upload answer blocks."""

from datetime import date, timedelta
import json
import re

import pytest

from smartbi.services import answer_blocks
from tests.analysis_cache_fixtures import MemoryCache
from tests.test_upload_daily_ask import FIXTURE, assert_complete, number, post, source_rows  # noqa: F401


@pytest.mark.parametrize("case", [case for case in FIXTURE["questions"] if case["id"] != "Q4"],
                         ids=lambda case: f"{case['locale']}-{case['id']}")
async def test_blocks_for_fixture_answers(monkeypatch, source_rows, case):
    locale, qid = case["locale"], case["id"]
    events, done, prompts, plans = await post(
        monkeypatch, case["question"], source_rows, locale=locale,
        plans=[{"intent": "no_metric", "missing": "蒸汽压力"}] if qid == "Q5" else None,
    )
    assert_complete(events, done)
    assert not prompts
    assert all("blocks" not in data for kind, data in events if kind != "done" and isinstance(data, dict))
    wire = done["blocks"]
    assert wire["schema"] == 1
    assert set(wire) == {"schema", "conclusion", "items"}
    for emphasized in wire["conclusion"]["emphasis"]:
        assert emphasized in wire["conclusion"]["text"] and emphasized in done["answer"]
    first, *rest = wire["items"]
    if qid == "Q5":
        assert plans and not rest and first["kind"] == "fields"
        assert first["fields"] == list(source_rows[0])
        assert len(first["followUps"]) == 2
        assert all(item["question"] in done["answer"] for item in first["followUps"])
    else:
        assert not plans
        assert rest[-1]["kind"] == "calculation"
        assert "产量" in rest[-1]["fields"]
        assert rest[-1]["dateRange"] == ["2026-08-08", "2026-11-05"]
        if qid == "Q1":
            assert first["type"] == "metrics"
            assert [item["display"] for item in first["items"]] == [f"{number('35640', locale)} kg"]
        elif qid == "Q2":
            assert first["type"] == "table" and first["initialView"] == "table"
            assert first["rowCount"] == 3
            assert first["columns"][1]["unit"] == "kg"
            assert first["rows"] == [
                [code, {"value": float(amount), "display": number(amount, locale)}]
                for code, amount in FIXTURE["byCode"].items()
            ]
            assert all(f"{key}: {cell['display']} kg" in done["answer"] for key, cell in first["rows"])
        elif qid == "Q3":
            assert first["type"] == "metrics"
            assert [item["display"] for item in first["items"]] == [
                f"{number(value, locale)} kg" for value in ("416.10", "376.32")
            ]
            dates = rest[0]
            assert dates["kind"] == "dates" and len(dates["items"]) == 2
            for metric, group, target in zip(first["items"], dates["items"], ("416.10", "376.32")):
                expected = [day for day, amount in FIXTURE["byDay"].items() if float(amount) == float(target)]
                assert group["values"] == expected
                assert len(re.findall(r"\d{4}-\d{2}-\d{2}", metric["context"])) == 3
                assert all(day in done["answer"] for day in expected)
    if locale != "zh-CN":
        # Original uploaded column names are provided as-is.
        ui_labels = [wire["conclusion"]["text"], *(part.get("title", "") for part in wire["items"])]
        assert not re.search(r"[\u3400-\u9fff]", " ".join(ui_labels))


@pytest.mark.parametrize("locale,daily,grouped", [
    ("zh-CN", "日均产量是多少？", "每个月的日均产量"),
    ("en-US", "What is the daily average production?", "What is the average daily production by month?"),
    ("it-IT", "Qual è la produzione media giornaliera?", "Qual è la produzione media giornaliera per mese?"),
])
async def test_average_blocks_use_recorded_days(monkeypatch, source_rows, locale, daily, grouped):
    events, done, prompts, plans = await post(monkeypatch, daily, source_rows, locale=locale)
    assert_complete(events, done)
    [metric] = done["blocks"]["items"][0]["items"]
    assert metric["display"] == f"{number('396', locale)} kg" and metric["display"] in done["answer"]
    assert not prompts and not plans
    events, done, prompts, plans = await post(monkeypatch, grouped, source_rows, locale=locale)
    assert_complete(events, done)
    assert not prompts and not plans
    table, warning, note, calculation = done["blocks"]["items"]
    assert [item["type"] for item in (table, warning, note, calculation)] == ["table", "note", "note", "details"]
    assert table["initialView"] == "chart" and not table["tableCollapsed"]
    assert [row[2]["value"] for row in table["rows"]] == [24, 30, 31, 5]
    assert [row[1]["display"] for row in table["rows"]] == [
        number(value, locale) for value in ("394.77", "396.98", "395.20", "400.94")
    ]
    assert [row[1]["value"] for row in table["rows"]] == done["charts"][0]["option"]["series"][0]["data"]
    assert all(f"{row[0]}: {row[1]['display']} kg" in done["answer"] for row in table["rows"])


@pytest.mark.parametrize("days", [2, 3, 20, 21, 31, 32])
async def test_time_series_table_limits(monkeypatch, days):
    rows = [{"日期": (date(2026, 8, 1) + timedelta(days=day)).isoformat(), "产量kg": day + 1}
            for day in range(days)]
    events, done, prompts, plans = await post(monkeypatch, "按日期汇总「产量kg」", rows)
    assert_complete(events, done)
    assert not prompts and not plans
    table = done["blocks"]["items"][0]
    assert table["rowCount"] == days and len(table["rows"]) == (10 if days > 20 else days)
    assert table["tableCollapsed"] is (days > 31)
    assert table["initialView"] == ("chart" if days >= 3 else "table")
    assert len(done["charts"][0]["option"]["series"][0]["data"]) == days
    assert f"{number(str(days), 'zh-CN')} kg" in done["answer"]


async def test_group_share_and_single_row_presentation(monkeypatch, source_rows):
    events, done, _, _ = await post(monkeypatch, "按「产品ID」汇总产量，并给出占比", source_rows)
    assert_complete(events, done)
    table = done["blocks"]["items"][0]
    assert table["columns"][2]["kind"] == "percent"
    assert sum(row[2]["value"] for row in table["rows"]) == pytest.approx(100)
    assert all(f"({row[2]['display']}%)" in done["answer"] for row in table["rows"])
    events, done, prompts, plans = await post(
        monkeypatch, "每个产品的产量合计", [row for row in source_rows if row["产品ID"] == "A01"],
    )
    assert_complete(events, done)
    assert not prompts and not plans
    assert [part["type"] for part in done["blocks"]["items"]] == ["metrics", "note", "details"]


@pytest.mark.parametrize("private_label", ["private@example.test", "保密配方A", "fedcba98-7654-4321-8000-123456789012"])
async def test_confidential_labels_never_reach_body_charts_or_cache(monkeypatch, private_label):
    rows = [{"产品ID": key, "产量kg": amount} for key, amount in [("PUBLIC", 21), ("OTHER", 32)]]
    cache = MemoryCache()
    question = "按「产品ID」汇总「产量kg」"
    events, safe, _, _ = await post(monkeypatch, question, rows, cache=cache)
    assert_complete(events, safe)
    assert "OTHER" in json.dumps(safe["blocks"]) and safe["charts"]
    rows[1]["产品ID"] = private_label
    events, withheld, prompts, plans = await post(monkeypatch, question, rows, cache=cache)
    assert_complete(events, withheld)
    assert not prompts and not plans
    assert private_label not in json.dumps(events, ensure_ascii=False)
    assert "blocks" not in withheld and not withheld["charts"]
    assert "需要隐藏" in withheld["answer"]
    assert len(cache.values) == 1


async def test_missing_fields_are_cleaned_in_both_views(monkeypatch):
    rows = [{"日期": "2026-08-08", "产量kg": 12, "保密配方": "hidden", "毛利金额": 96170}]
    events, done, _, _ = await post(
        monkeypatch, "蒸汽压力是多少？", rows, plans=[{"intent": "no_metric", "missing": "蒸汽压力"}],
    )
    assert_complete(events, done)
    assert done["blocks"]["items"][0]["fields"] == ["日期", "产量kg"]
    assert all(value not in json.dumps(done, ensure_ascii=False) for value in ("保密配方", "毛利金额", "96170"))


async def test_blocks_cache_version_and_legacy_text_fallback(monkeypatch, source_rows):
    cache = MemoryCache()
    question = "「产量」合计多少？"
    _, first, _, _ = await post(monkeypatch, question, source_rows, cache=cache)
    events, hit, _, _ = await post(monkeypatch, question, source_rows, cache=cache)
    assert_complete(events, hit)
    assert not first["cacheHit"] and hit["cacheHit"]
    assert hit["blocks"] == first["blocks"] and hit["cacheToken"] == first["cacheToken"]

    monkeypatch.setattr(answer_blocks, "SCHEMA", 2)
    _, changed, _, _ = await post(monkeypatch, question, source_rows, cache=cache)
    assert changed["blocks"]["schema"] == 2 and not changed["cacheHit"]
    assert changed["cacheToken"] != first["cacheToken"]

    explain = "请概述源表记录。"
    events, plain, prompts, _ = await post(monkeypatch, explain, source_rows, cache=cache, answer="表中有生产记录。")
    assert_complete(events, plain)
    assert prompts and "blocks" not in plain
    events, legacy_hit, prompts, _ = await post(monkeypatch, explain, source_rows, cache=cache, answer="不会使用这段正文。")
    assert_complete(events, legacy_hit)
    assert not prompts and legacy_hit["cacheHit"]
    assert legacy_hit["answer"] == plain["answer"] and "blocks" not in legacy_hit
