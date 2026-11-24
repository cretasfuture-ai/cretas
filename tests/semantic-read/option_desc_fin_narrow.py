"""Fixed-candidate finance ablation and paired confirmation. No business writes."""
import argparse
import asyncio
from collections import Counter
import hashlib
import json
import logging
from pathlib import Path
import shlex
import subprocess
import sys

from option_desc_fin_eval import choice_inputs, distribution, emit, load_service_environment


CODES = ("BALANCE_SHEET_QUERY", "CASHFLOW_STATEMENT_QUERY", "INCOME_STATEMENT_QUERY",
         "REPORT_DASHBOARD_OVERVIEW", "REPORT_FINANCE")
MODELS = ("luna", "aliyun")
BASELINE, COMBINATION = "baseline", "combination"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def index(rows):
    return {row["id"]: row for row in rows if row.get("kind") == "case"}


def catalog(ref):
    raw = subprocess.check_output(["git", "show", f"{ref}:{CATALOG}"], cwd=ROOT)
    return {row["intent_code"]: row for row in json.loads(raw)["canonical_intents"]}


def wording(row):
    return {field: row[field] for field in ("intent_name", "description")}


def prepare(args):
    old, new = catalog(BASE), catalog("19f0df2c7b")
    changed = {code for code in old if wording(old[code]) != wording(new[code])}
    assert len(changed) == 10 and set(CODES) <= changed
    original = read_trace(args.original)
    input_hashes = {"regression": digest(args.regression.read_bytes()), "fresh": digest(args.fresh.read_bytes())}
    setup = next(row for row in original if row["kind"] == "setup")
    assert setup["input_hashes"]["regression"] == input_hashes["regression"]
    digest_cases = index(read_trace(args.aa)) | index(read_trace(args.aa_retry))
    observed = index(original) | index(read_trace(args.original_retry))
    entries = read_trace(args.regression)
    assert len(entries) == 275 and set(observed) == {row["record_id"] for row in entries}
    cases = []
    for row in entries:
        case_id = row["record_id"]
        arm = observed[case_id]["arms"][BASELINE]
        saved_aa = digest_cases.get(case_id, {})
        saved = {model: arm[model] if arm[model].get("first") else saved_aa.get("choice", {}).get(model, {})
                 for model in MODELS}
        cases.append(dict(id=case_id, question=row["text"], gold=row["label"], group="regression",
                          options=list(arm["candidate_sources"]), saved=saved,
                          fingerprints=saved_aa.get("fingerprints", {}).get(BASELINE, {})))
    previous = None
    if args.confirm_from:
        previous = read_trace(args.confirm_from)
        assert next(row for row in previous if row["kind"] == "setup")["hashes"] == input_hashes
        final = next(row for row in previous if row["kind"] == "report")
        kept = final["selected"]
        assert set(kept) <= set(CODES)
        spent = final["reserved_usd"]
        fresh = json.loads(args.fresh.read_text(encoding="utf-8"))
        assert len(fresh) >= 20 and len({row["question"] for row in fresh}) == len(fresh)
        assert not {row["question"] for row in fresh} & {row["question"] for row in cases}
        common = [*CODES, "REPORT_SALES_MARGIN_SUMMARY", "PERIOD_REQUEST_CLOSE", "PERIOD_CONFIRM_CLOSE",
                  "FINANCE_PAYMENT_RECORD", "PURCHASE_FINANCE_APPROVE", "UNSUPPORTED_CAPABILITY"]
        cases += [dict(row, group="new_finance", options=common) for row in fresh]
    else:
        kept, spent = None, 0.0
    return dict(old={code: wording(old[code]) for code in sorted(changed)},
                new={code: wording(new[code]) for code in CODES}, cases=cases, kept=kept, spent=spent,
                previous=index(previous) if previous else {},
                components=next(row["components"] for row in original if row["kind"] == "preflight"),
                hashes=input_hashes)


def run(args):
    here = Path(__file__).resolve().parent
    packet = dict(payload=prepare(args), script=Path(__file__).read_text(encoding="utf-8"),
                  eval_helper=(here / "option_desc_fin_eval.py").read_text(encoding="utf-8"))
    bootstrap = (
        "import json,sys,types; p=json.load(sys.stdin); "
        "m=types.ModuleType('option_desc_fin_eval'); sys.modules[m.__name__]=m; "
        "exec(compile(p['eval_helper'],'option_desc_fin_eval.py','exec'),m.__dict__); "
        "g={'__name__':'remote_ablation'}; exec(compile(p['script'],'option_desc_fin_narrow.py','exec'),g); "
        "g['remote'](p['payload'])"
    )
    command = f"cd {shlex.quote(REMOTE_ROOT)} && PYTHONDONTWRITEBYTECODE=1 venv-current/bin/python -c {shlex.quote(bootstrap)}"
    with args.output.open("wb") as output:
        return subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", args.host, command],
                              input=json.dumps(packet, ensure_ascii=True).encode(), stdout=output).returncode


try:
    from run_option_desc_fin_eval import BASE, CATALOG, ROOT, REMOTE_ROOT, read_trace
except ImportError:
    if __name__ != "remote_ablation":
        raise


class Budget:
    def __init__(self, spent):
        self.spent = spent
        self.counts = Counter()

    def reserve(self, model, amount):
        if self.spent + amount > 0.6:
            return False
        self.spent += amount
        self.counts[model] += 1
        return True


async def evaluate(payload):
    import asyncpg
    from ai.config import default_config as cfg
    from ai.db import SELECT_SQL, _is_write_row, filter_intents_for_request
    from ai.legacy_exit_metrics import get_luna_failure_reason
    from ai.matcher.decision import CLARIFY_KEY, NONE_KEY, DecisionMatcher
    from ai.matcher.fallback_combo import FallbackThresholds, aliyun_intent, decide_v3, qwen_act
    from common import llm_router
    from smartbi.config import get_settings

    assert all(digest(Path(path).read_bytes()) == value for path, value in payload["components"].items())
    budget = Budget(payload["spent"])
    # Exclude paid generation fallbacks. Bound Qwen to one verified flash
    # provider attempt and max_tokens=1 from the production action builder.
    chain = llm_router._build_chain(llm_router.SLOT.DECISION)
    flash = next(pair for pair in chain if pair[0].startswith("aliyun_") and pair[1] == "qwen3.8-flash")
    build_chain = llm_router._build_chain
    llm_router._build_chain = lambda slot: [flash] if slot == llm_router.SLOT.DECISION else build_chain(slot)
    assert llm_router.decision_choice_enabled() and llm_router.aliyun_decision_enabled()
    original_choice = llm_router.call_decision_choice

    async def single_choice(*args, **kwargs):
        kwargs["timeout"] = 8.0
        return await original_choice(*args, **kwargs)

    llm_router.call_decision_choice = single_choice
    matcher = DecisionMatcher(timeout_s=max(cfg.decision_timeout_s, 8), k=cfg.decision_k)
    thresholds = FallbackThresholds.from_env()
    pool = await asyncpg.create_pool(get_settings().food_kb_db_url, min_size=1, max_size=1,
                                     server_settings={"default_transaction_read_only": "on"})
    try:
        async with pool.acquire() as conn:
            assert await conn.fetchval("SHOW transaction_read_only") == "on"
            source = await conn.fetch(SELECT_SQL)
    finally:
        await pool.close()
    rows = {row["intent_code"]: dict(row) for row in filter_intents_for_request(source, "F006", "FACTORY")}
    for code, text in payload["old"].items():
        rows[code].update(text)
    modes = {code: "WRITE" if _is_write_row(row) else "READ" for code, row in rows.items()}
    # These two workflow entries were independently classified in the original
    # review. Runtime classification covers remaining configured write actions.
    modes.update(INVENTORY_GAIN_INBOUND="WRITE", SSOP_SCHEDULE_PLAN_CREATE="WRITE")
    emit(dict(kind="setup", hashes=payload["hashes"], read_only=True,
              qwen_model=flash[1], count=len(payload["cases"]), selected=payload["kept"]))
    role = "factory_super_admin"

    async def measure(case):
        q = case["question"]
        options = [rows[code] for code in case["options"] if code not in (NONE_KEY, CLARIFY_KEY)]
        selected = payload["kept"]
        arms = {BASELINE: (), **({code: (code,) for code in CODES} if selected is None else {COMBINATION: selected})}
        previous = payload["previous"].get(case["id"], {})
        saved = {**case.get("saved", {}), **previous.get("arms", {}).get(BASELINE, {})}
        fingerprints = {**case.get("fingerprints", {}), **previous.get("fingerprints", {}).get(BASELINE, {})}
        cache, results, hashes = {}, {}, {}

        async def choice(model, variant, inputs, fingerprint):
            if fingerprints.get(model) == fingerprint and saved.get(model, {}).get("first"):
                return saved[model]
            for prior_arm, prior_hashes in previous.get("fingerprints", {}).items():
                prior = previous["arms"][prior_arm].get(model, {})
                if prior_hashes.get(model) == fingerprint and prior.get("first"):
                    return prior
            if model == "luna":
                if not budget.reserve(model, (len(inputs) + 256) * 0.15 / 1_000_000):
                    return {"error": "cap"}
                result = await matcher.choose_luna(q, role, variant, special_options=True)
                return distribution(result, get_luna_failure_reason())
            budget.reserve(model, 0)
            try:
                return distribution(await aliyun_intent(matcher, q, role, variant, None, timeout=5.0))
            except Exception as exc:
                return {"error": type(exc).__name__}

        for arm, on in arms.items():
            options_variant = [{**row, **payload["new"][row["intent_code"]]} if row["intent_code"] in on else row
                               for row in options]
            inputs = choice_inputs(q, role, options_variant, matcher)
            hashes[arm] = {model: digest(inputs[model]) for model in MODELS}
            keys = [(model, hashes[arm][model]) for model in MODELS]
            calls = [key for key in keys if key not in cache]
            values = await asyncio.gather(*(choice(model, options_variant, inputs[model], fingerprint)
                                            for model, fingerprint in calls))
            cache.update(zip(calls, values))
            results[arm] = {model: cache[model, fingerprint] for model, fingerprint in keys}
        if selected is not None:
            ali_a, ali_b = (results[arm]["aliyun"].get("probabilities") for arm in (BASELINE, COMBINATION))
            if ali_a and ali_b and list(ali_a.items()) == list(ali_b.items()):
                for arm in arms:
                    results[arm]["combo"] = {"identical": True}
            elif ali_a and ali_b and budget.reserve("qwen", (4096 + len(q.encode())) * 0.20 / 1_000_000):
                try:
                    act = await qwen_act(matcher, q, role, None)
                    for arm, probs in zip(arms, (ali_a, ali_b)):
                        verdict = decide_v3(dict(intent=probs, act=act, clarify_p=act.get("NEED_CLARIFY", 0)),
                                            thresholds.clarify, thresholds.read, modes=modes,
                                            margin_t=thresholds.margin, write_t=thresholds.write)
                        results[arm]["combo"] = {"first": verdict["intent"] or NONE_KEY, "outcome": verdict["outcome"]}
                except Exception as exc:
                    for arm in arms:
                        results[arm]["combo"] = {"error": type(exc).__name__}
        return dict(kind="case", id=case["id"], group=case["group"], gold=case["gold"],
                    expected_mode=case.get("mode") or modes.get(case["gold"], "READ"), arms=results, fingerprints=hashes)

    results = []
    cases = payload["cases"]
    for offset in range(0, len(cases), 2):
        batch = await asyncio.gather(*(measure(case) for case in cases[offset:offset + 2]))
        for row in batch:
            emit(row)
            results.append(row)
        if any(value.get("error") in ("timeout", "cb_open") for row in batch
               for arm in row["arms"].values() for value in arm.values()):
            await asyncio.sleep(5.0)
    variants = CODES if payload["kept"] is None else (COMBINATION,)
    report = {variant: summarize(results, modes, variant) for variant in variants}
    selected = ([code for code, value in report.items() if
                 sum(value[model]["net"] for model in MODELS) > 0 and
                 all(value[model]["write_new"] == value[model]["affected_missing"] == 0 for model in MODELS)]
                if payload["kept"] is None else payload["kept"])
    by_group = ({group: summarize([row for row in results if row["group"] == group], modes, COMBINATION)
                for group in ("regression", "new_finance")} if payload["kept"] is not None else {})
    emit(dict(kind="report", selected=selected, variants=report, by_group=by_group,
              reserved_usd=budget.spent, calls=dict(budget.counts)))


def summarize(results, modes, variant):
    tally = {model: Counter(net=0, write_new=0, affected_missing=0) for model in (*MODELS, "combo")}
    for row in results:
        gold = row["gold"]
        a, b = (row["arms"][arm] for arm in (BASELINE, variant))
        for model, counts in tally.items():
            if model == "combo" and (model not in a and variant != COMBINATION):
                continue
            if model == "combo" and a.get(model, {}).get("identical"):
                counts["structural_ties"] += 1
                continue
            first, second = (arm.get(model, {}).get("first") for arm in (a, b))
            if first is None or second is None:
                counts["missing"] += 1
                fingerprints = row["fingerprints"]
                compared_model = "aliyun" if model == "combo" else model
                if fingerprints[BASELINE][compared_model] != fingerprints[variant][compared_model]:
                    counts["affected_missing"] += 1
                continue
            counts["paired"] += 1
            counts["baseline_hit"] += first == gold
            counts["candidate_hit"] += second == gold
            counts["net"] += int(second == gold) - int(first == gold)
            # An existing wrong route is still new if the selected write target
            # changes. Losing the correct route on a write query also counts.
            mode = row["expected_mode"]
            if second != first and second != gold and (mode == "WRITE" or modes.get(second) == "WRITE"):
                counts["write_new"] += 1
    return {model: dict(counts) for model, counts in tally.items()}


def remote(payload):
    logging.disable(logging.CRITICAL)
    load_service_environment()
    asyncio.run(evaluate(payload))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("regression", "original", "original-retry", "aa", "aa-retry", "fresh", "output"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    parser.add_argument("--confirm-from", type=Path)
    parser.add_argument("--host", required=True)
    sys.exit(run(parser.parse_args()))
