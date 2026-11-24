"""Blind A/B of catalog text with the running matcher components and read-only recall.

The input on stdin contains catalogs and questions (never the blind key). The
evaluation is executed in a separate process with the matcher service environment.
It calls model providers and read-only retrieval, and never dispatches business tools.
"""
import asyncio
from dataclasses import replace
import hashlib
import json
import logging
import os
from pathlib import Path
import subprocess
import sys


def load_service_environment():
    pid = subprocess.check_output(
        ["systemctl", "show", "cretas-python", "-p", "MainPID", "--value"], text=True
    ).strip()
    for entry in Path(f"/proc/{pid}/environ").read_bytes().split(b"\0"):
        if b"=" in entry:
            key, value = entry.split(b"=", 1)
            os.environ[os.fsdecode(key)] = os.fsdecode(value)


def emit(row):
    print(json.dumps(row, ensure_ascii=False, allow_nan=False), flush=True)


def rank(probabilities):
    if not probabilities or max(probabilities.values()) <= 0:
        return None
    return max(probabilities, key=probabilities.get)


async def evaluate(payload):
    import asyncpg
    from ai.config import default_config as cfg
    from ai.db import SELECT_SQL, filter_intents_for_request
    from ai.legacy_exit_metrics import start_decision_trace
    from ai.matcher import fallback_combo, decision
    from ai.matcher.candidates import BlendRetriever
    from ai.matcher.rerank import RerankClient
    from common.llm_router import aliyun_decision_enabled, decision_choice_enabled

    if not all((decision_choice_enabled(), aliyun_decision_enabled(), cfg.rerank_url, cfg.rerank_key)):
        raise RuntimeError("a required model or reranker is unavailable")
    emit({"kind": "preflight", "components": {
        path: hashlib.sha256(Path(path).read_bytes()).hexdigest() for path in (
            "ai/matcher/decision.py", "ai/matcher/fallback_combo.py", "ai/matcher/candidates.py",
            "ai/matcher/rerank.py", "common/llm_router.py")},
          "decision_k": cfg.decision_k, "rerank_pool_k": cfg.rerank_pool_k,
          "rerank_top_k": cfg.rerank_top_k, "decision_special_options": cfg.decision_special_options})
    if not payload.get("cases"):
        return

    from smartbi.config import get_settings

    # Use a separate pool with a read-only default on every connection.
    pool = await asyncpg.create_pool(
        get_settings().food_kb_db_url, min_size=1, max_size=2, command_timeout=30,
        server_settings={"default_transaction_read_only": "on"})
    try:
        async with pool.acquire() as conn:
            if await conn.fetchval("SHOW transaction_read_only") != "on":
                raise RuntimeError("recall session is not read-only")
            visible = filter_intents_for_request(await conn.fetch(SELECT_SQL), "F006", "FACTORY")
        catalogs = []
        for key in ("baseline", "candidate"):
            catalog = {row["intent_code"]: row for row in payload[key]}
            rows = {row["intent_code"]: dict(row) for row in visible}
            for code in payload["changed_codes"]:
                if code not in rows:
                    raise RuntimeError(f"catalog option not visible: {code}")
                rows[code].update({field: catalog[code][field] for field in ("intent_name", "description")})
            catalogs.append(rows)
        emit({"kind": "setup", "read_only": True, "visible_rows": len(visible),
              "case_count": len(payload["cases"]), "input_hashes": payload["input_hashes"]})
        retriever = BlendRetriever(pool, top_k=cfg.decision_k, blend=cfg.decision_candidate_blend)
        reranker = RerankClient(cfg.rerank_url, cfg.rerank_key, timeout_s=cfg.rerank_timeout_s)
        matcher = decision.DecisionMatcher(timeout_s=cfg.decision_timeout_s, k=cfg.decision_k)
        thresholds = fallback_combo.FallbackThresholds.from_env()
        # Separate time budget from selection policy. Provider retries do not
        # substitute another model for the intended A/B arm.
        thresholds = replace(thresholds, aliyun_timeout_s=max(5.0, thresholds.aliyun_timeout_s))
        emit({"kind": "settings", "aliyun_timeout_s": thresholds.aliyun_timeout_s,
              "luna_timeout_s": min(3.0, cfg.decision_timeout_s / 2), "rerank_timeout_s": cfg.rerank_timeout_s})

        async def pair(case):
            from ai.embedding import _request_embedding_cache

            cache = _request_embedding_cache.set({})
            start_decision_trace()
            try:
                return await compare(case, catalogs, cfg, retriever, reranker, matcher, thresholds)
            finally:
                _request_embedding_cache.reset(cache)

        for offset in range(0, len(payload["cases"]), 2):
            cases = payload["cases"][offset:offset + 2]
            outcomes = await asyncio.gather(*(pair(case) for case in cases), return_exceptions=True)
            for case, result in zip(cases, outcomes):
                if isinstance(result, BaseException):
                    emit({"kind": "error", "id": case["id"], "stage": type(result).__name__})
                else:
                    emit(result)
    finally:
        await pool.close()


async def compare(case, catalogs, cfg, retriever, reranker, matcher, thresholds):
    from ai.db import _is_write_row
    from ai.legacy_exit_metrics import get_luna_failure_reason
    from ai.matcher.decision import CLARIFY_KEY, NONE_KEY, intent_text
    from ai.matcher.fallback_combo import aliyun_intent, decide_v3, qwen_act

    query = case["question"]
    role = case.get("role", "factory_super_admin")
    prior = case.get("previous", {})
    pool_codes = prior.get("vector_pool")
    if pool_codes is None:
        pool = await retriever.match(query, "F006", "FACTORY", top_k=cfg.rerank_pool_k)
        pool_codes = [item.intentCode for item in pool if item.intentCode in catalogs[0]]
    # Pin vector recall for both catalog variants, since no embedding corpus is part of this PR.
    if not pool_codes:
        return {"kind": "error", "id": case["id"], "stage": "vector_recall"}

    reranked = {}
    option_reads = {}
    action = prior.get("qwen_action")
    alternatives = {}
    for arm in (case["first"], "candidate" if case["first"] == "baseline" else "baseline"):
        rows = catalogs[arm == "candidate"]
        previous = prior.get("arms", {}).get(arm, {})
        if "candidate_sources" in previous:
            sources = {code: source for code, source in previous["candidate_sources"].items()
                       if code not in (NONE_KEY, CLARIFY_KEY)}
            codes = list(sources)
        else:
            documents = tuple(intent_text(rows[code])[:120] for code in pool_codes)
            if documents not in reranked:
                reranked[documents] = await reranker.scores(query, list(documents))
            scores = reranked[documents]
            if scores and len(scores) == len(pool_codes):
                selected = sorted(zip(pool_codes, scores), key=lambda item: -item[1])[:cfg.rerank_top_k]
                codes = [code for code, _ in selected]
                sources = {code: ["blend_vector", "rerank"] for code in codes}
            else:
                shortlist = await matcher.shortlist(query, role, list(rows.values()))
                if shortlist is None:
                    alternatives[arm] = {"stage": "shortlist"}
                    continue
                codes = list(dict.fromkeys(shortlist + pool_codes[:cfg.decision_k]))[:cfg.decision_k]
                sources = {code: (["shortlist"] if code in shortlist else [])
                           + (["blend_vector"] if code in pool_codes[:cfg.decision_k] else []) for code in codes}
        options = [rows[code] for code in codes]
        identity = tuple((code, intent_text(rows[code])) for code in codes)
        reused = identity in option_reads
        if not reused:
            async def luna_choice():
                if previous.get("luna", {}).get("first"):
                    return previous["luna"]
                result = await matcher.choose_luna(query, role, options, special_options=True)
                return distribution(result, get_luna_failure_reason())

            async def aliyun_choice():
                if previous.get("aliyun", {}).get("first"):
                    return previous["aliyun"]
                return distribution(await aliyun_intent(matcher, query, role, options, None,
                                                        timeout=thresholds.aliyun_timeout_s))

            luna, aliyun = await asyncio.gather(
                luna_choice(), aliyun_choice(), return_exceptions=True,
            )
            option_reads[identity] = tuple(result if isinstance(result, dict) else distribution(result)
                                          for result in (luna, aliyun))
        luna, aliyun = option_reads[identity]
        ali_probs = aliyun.get("probabilities")
        if not isinstance(action, dict) and ali_probs and case.get("suite") == "blind":
            try:
                action = await asyncio.wait_for(qwen_act(matcher, query, role, None), thresholds.qwen_timeout_s)
            except Exception as exc:
                action = type(exc).__name__
        fallback = None
        if ali_probs and isinstance(action, dict):
            fallback = decide_v3({"intent": ali_probs, "act": action, "clarify_p": action.get("NEED_CLARIFY", 0)},
                                 thresholds.clarify, thresholds.read,
                                 modes={code: "WRITE" if _is_write_row(rows[code]) else "READ" for code in codes},
                                 margin_t=thresholds.margin, write_t=thresholds.write)
        opts, special = matcher._choice_setup(query, options, True)
        aliyun_order = [row["intent_code"] for row in opts[:-special]] + [NONE_KEY, CLARIFY_KEY]
        alternatives[arm] = {
            "candidate_sources": {**sources, NONE_KEY: ["special"], CLARIFY_KEY: ["special"]},
            "aliyun_order": aliyun_order, "same_prompt_reused": reused,
            "luna": luna, "aliyun": aliyun, "combo": fallback,
        }
    return {"kind": "case", "id": case["id"], "suite": case["suite"], "arms": alternatives,
            "vector_pool": pool_codes, "qwen_action": action}


def distribution(result, reason=None):
    if not isinstance(result, dict):
        return {"error": type(result).__name__ if result is not None else reason or "no_distribution"}
    return {"first": rank(result), "probabilities": result}


if __name__ == "__main__":
    # Provider exception details may include endpoint material. The trace above
    # emits only allowlisted fields and exception class names.
    logging.disable(logging.CRITICAL)
    load_service_environment()
    asyncio.run(evaluate(json.load(sys.stdin)))
