"""Offline proofs for the shared provider boundary and its independent scanner."""
import json
import random
from dataclasses import asdict
from unicodedata import normalize
from unittest.mock import AsyncMock

import httpx
import pandas as pd
import pytest

from smartbi.services.upload_ask import answer_upload
from smartbi.services.upload_ask.capability import Factory, Upload
from smartbi.services.upload_ask.decide import Decisions, Gates, Unavailable, options
from smartbi.services.upload_ask.egress import Mask, RedactionError, WireText
from smartbi.services.upload_ask.entity_scan import scan
from smartbi.services.upload_ask.plan import Filter, Measure, Plan, Rejected
from smartbi.services.upload_ask.schema_card import build_card

GATES = Gates(.6, .15, .8, .8)


def _payload(request):
    return json.loads(request.prompt.split("\n", 1)[1])


def _fold(text):
    return normalize("NFKC", text).casefold()


@pytest.mark.parametrize("route", ["native", "json", "fallback"])
async def test_randomized_aliases_are_masked_before_selecting_table(route):
    rng = random.Random(2160)
    for _ in range(10):
        bits = rng.randrange(100000, 999999)
        # Use independent transformations for case expansion, Unicode
        # composition and compatibility-width variants.
        names = [f"Straße-{bits}", f"Café-{bits}", f"Box-{bits}"]
        variants = [names[0].upper(), normalize("NFD", names[1]),
                    "".join(chr(ord(ch)+65248) if ch.isascii() else ch for ch in names[2])]
        variants += [f"{bits:,}.00", f"{bits:,}".replace(",", ".") + ",00", "7 gennaio 2026", "01/07/2026"]
        protected = [*names, str(bits), "2026-01-07", f"QuotedOutside{bits}"]
        title = f"PrivateSheet{bits}"
        # Take the first slot over both cards. The second candidate contains
        # the names and values; none of them are in the first card.
        first = Upload("a", "F", "Other report", "v", pd.DataFrame([{"question": "1", "qty": 2}]))
        second = Upload("b", "F", title, "v", pd.DataFrame({
            "question": names, "日期": ["2026-01-07"] * 3, "秘制品数量": [bits, bits, bits],
        }))
        query = " / ".join(variants) + f" «QuotedOutside{bits}»"
        old = Plan(measures=[Measure(id="id", col=f"OldColumn{bits}", agg="sum")],
                   filters=[Filter(col=f"OldFilterColumn{bits}", op="eq", quote=f"OldQuote{bits}",
                                   candidate=f"OldCandidate{bits}")],
                   rejected=[Rejected(quote=f"OldRejected{bits}", why="table_reference")])
        attempts = []

        async def native(req):
            attempts.append(req)
            if route == "fallback":
                raise RuntimeError(f"private transport {query}")
            return {key: float(label == "都不是") for key, label in req.choices}

        async def json_backend(req):
            attempts.append(req)
            return next(key for key, label in req.choices if label == "都不是")

        factory = Factory("F", True, GATES, frozenset({"table"}) if route == "json" else frozenset(),
                          json_backend, native)
        for previous in ((f"OldText{bits}", old), (f"OldText{bits}",)):
            attempts.clear()
            result = await answer_upload(factory, [first, second], query, previous, "it-IT")
            assert result.reason == "no_upload" and len(attempts) == (2 if route == "fallback" else 1)
            assert len({req.prompt for req in attempts}) == len(attempts)
            for req in attempts:
                assert req.slot == "table"
                payload = _payload(req)
                data = json.dumps(asdict(req), ensure_ascii=False)
                for secret in (*protected, title, *variants, *(f"Old{s}{bits}" for s in
                                                                 ("Text", "Column", "FilterColumn", "Candidate", "Quote", "Rejected"))):
                    assert _fold(secret) not in _fold(data)
                assert "question" in payload  # Protocol key survives an identically named column.
                assert bool(payload["history"]) is (len(previous) == 2)
                assert payload["entities"]
                for _, _, start, end, text, _ in payload["entities"]:
                    assert payload["question"][start:end] == text

        # Inject exactly the fields the replacer could have missed. The second
        # check sees decoded content, including alternate decimal/date syntax.
        detector = Mask(protected, "it-IT")
        for value in variants:
            with pytest.raises(RedactionError):
                detector.encode({"question": [WireText(value)]})
        with pytest.raises(RedactionError):
            detector.encode({"question": bits})


def test_alias_collision_overlap_offsets_and_quantity_unit():
    card = build_card(pd.DataFrame({
        "品名": ["金桂", "金桂和风", "A12", "Ａ１２"], "Unit": ["kg"] * 4, "Quantity (kg)": [1, 1, 1, 1],
    }), version="v")
    question = "金桂和风 A12 1 kg ⟦arbitrary-0⟧"
    entities = scan(question, card)
    d = Decisions(card, question, entities, GATES, True)
    entity = next(e for e in entities if e.quote == "A12")
    offered = options("fuzzy", card, entity=entity)
    first, second = (d.request("fuzzy", offered, entity.id) for _ in range(2))
    a, b = _payload(first), _payload(second)
    assert a["question"] != b["question"]
    assert "〔" in a["question"] and "〕" in a["question"] and "⟦arbitrary-0⟧" not in first.prompt
    assert " kg " in a["question"] and a["columns"][2][2] == "kg"
    assert first.choices[0][1] != first.choices[1][1]
    overlaps = [record[4] for record in a["entities"] if record[1] == "value" and record[4] in a["question"]]
    assert len(set(overlaps)) >= 3
    for _, _, start, end, text, _ in a["entities"]:
        assert a["question"][start:end] == text


async def test_configured_adapter_protects_final_http_json(monkeypatch):
    from common import llm_client, llm_router
    from common.llm_decision_guard import DecisionsGuard

    captured = []

    def reply(request):
        payload = json.loads(request.content)
        captured.append(payload)
        [question] = payload["questions"]
        return httpx.Response(200, json={"answers": [{
            "type": "choice", "name": question["name"],
            "probabilities": [{"value": c["value"], "probability": float(c["description"] == "都不是")}
                              for c in question["choices"]],
        }]})

    monkeypatch.setattr(llm_router, "decision_choice_enabled", lambda: True)
    monkeypatch.setattr(llm_router, "egress_proxy_url", lambda: "offline")
    monkeypatch.setattr(llm_router, "_provider_config", lambda _: ("https://offline.invalid", "offline-test"))
    monkeypatch.setattr(llm_router, "_refuse_reason", lambda *_: None)
    monkeypatch.setattr(llm_router, "_quota_should_skip", lambda _: False)
    monkeypatch.setattr(llm_router, "_quota_record_success", lambda _: None)
    monkeypatch.setattr(llm_router, "_log_cache_and_record_budget", lambda *_: None)
    monkeypatch.setattr(llm_router, "_decisions_guard", DecisionsGuard())
    monkeypatch.setattr(llm_client, "_egress_factory", lambda: None)
    monkeypatch.setattr(llm_client, "_names_for_this_request", AsyncMock(return_value=[]))
    async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as transport:
        redacting = llm_client._RedactingLLMClient(transport)
        monkeypatch.setattr(llm_router, "get_decision_http_client", lambda *_: redacting)
        rows = pd.DataFrame({"Client": ["Straße", "Café"], "Date": ["2026-01-07"] * 2,
                             "Quantity": [1200, 800]})
        source = Upload("s", "F", "Restricted sheet", "v", rows)
        query = "STRASSE Cafe\u0301 1.200,00 7 gennaio 2026 «Outside Label»"
        out = await answer_upload(Factory("F", True, GATES), [source], query, ["Old free text"], "it-IT")
    assert out.reason == "no_upload" and len(captured) == 1
    [body] = captured
    serialized = _fold(json.dumps(body, ensure_ascii=False))
    assert all(_fold(raw) not in serialized for raw in
               ("STRASSE", "Café", "1.200,00", "7 gennaio 2026", "Outside Label", "Old free text"))
    details = json.loads(body["input"].split("\n", 1)[1])
    for _, _, start, end, quote, _ in details["entities"]:
        assert details["question"][start:end] == quote


@pytest.mark.parametrize(("locale", "prefix"), [("en-US", "How much "), ("it-IT", "Quanto ")])
@pytest.mark.parametrize(("suffix", "kind"), [("2026-01-07", "date"), ("ZX912", "value"), ("QZ671", "code")])
def test_latin_name_abuts_date_or_code(locale, prefix, suffix, kind):
    card = build_card(pd.DataFrame({"Client": ["Maple"], "SKU": ["ZX912"], "Date": ["2026-01-07"]}), version="v")
    entities = scan(prefix + "Maple" + suffix + "?", card, locale=locale)
    assert any(e.quote == "Maple" and ("Client", "Maple") in e.candidates for e in entities)
    assert any(e.quote == suffix and e.kind == kind for e in entities)


@pytest.mark.parametrize("locale", ["zh-CN", "en-US", "it-IT"])
async def test_transport_exception_and_public_errors_have_no_source_text(locale, caplog):
    hidden = "Secret Cypress 57328"
    frame = pd.DataFrame({"Client": [hidden], "Quantity": [3]})
    card = build_card(frame, version="v")

    async def broken(_):
        raise RuntimeError(hidden)

    d = Decisions(card, hidden, scan(hidden, card), GATES, True, json_transport=broken, decision_transport=broken)
    with pytest.raises(Unavailable) as error:
        await d.select("ask")
    assert error.value.__context__ is error.value.__cause__ is None
    assert hidden not in str(error.value) + caplog.text
    factory = Factory("F", True, GATES, json_transport=broken, decision_transport=broken)
    out = await answer_upload(factory, [Upload("s", "F", hidden, "v", frame)], hidden, (), locale)
    assert out.reason == "decision_unavailable" and hidden not in repr(out)
    assert out.message == {"zh-CN": "暂时无法完成问数，请稍后重试。", "en-US": "The question could not be processed. Please try again.",
                           "it-IT": "Impossibile elaborare la domanda. Riprova più tardi."}[locale]
