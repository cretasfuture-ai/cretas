"""Chinese output validation at the normal Ask SSE entry point."""

import pytest

from tests.test_upload_ask_stream_delivery import _clean_agg_cache, post  # noqa: F401


@pytest.mark.parametrize("answer", [
    "The production records are in the table.",
    "On the table, the product is Classic Beef.",
    "源表记录可供核对。 The production records are in the table.",
])
async def test_chinese_ask_does_not_display_foreign_model_prose(monkeypatch, answer):
    events, done, prompts, _ = await post(monkeypatch, "请概述源表记录。", answer, "zh-CN")
    assert len(prompts) == 1
    assert done["incomplete"] and done["incompleteReason"] == "language_mismatch"
    assert done["charts"] == []
    assert "暂时无法提供可核实的中文答复" in done["answer"]
    assert "".join(text for kind, text in events if kind == "chunk") == done["answer"]
    assert "the table" not in done["answer"]


@pytest.mark.parametrize("answer", [
    "源表记录可供核对。",
    "Classic Beef 是源表登记的产品名称。",
    "可使用产品编码 A01 核对原始记录。",
    "源表记录包含 kg 单位。",
    "SKU 用于区分产品记录。",
    "源表中保留了 ABC-XL 作为产品编码。",
    "源表中的 OEM 列可用于核对。",
    "记录支持 QA 人员复核。",
    "请以原始 Excel 数据为准。",
    "编号 C01 可用来核对源表的记录。",
])
async def test_chinese_ask_keeps_normal_prose_with_business_terms(monkeypatch, answer):
    _, done, prompts, _ = await post(monkeypatch, "请概述源表记录。", answer, "zh-CN")
    assert len(prompts) == 1
    assert done["success"] and not done.get("incomplete") and done["answer"] == answer
