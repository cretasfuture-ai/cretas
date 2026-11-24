"""Prepare, run, or score OPTION-DESC-FIN without exposing the blind key to the runner."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import shlex
import subprocess
import sys


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
CATALOG = "backend/python/ai/data/factory-intent-catalog.json"
BASE = "40b05f137c3cadc5cda697edf8a6a0ca195d3446"
REMOTE_ROOT = "/www/wwwroot/cretas/code/backend/python"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def catalog_pair():
    old_raw = subprocess.check_output(["git", "show", f"{BASE}:{CATALOG}"], cwd=ROOT)
    new_raw = (ROOT / CATALOG).read_bytes()
    old, new = json.loads(old_raw), json.loads(new_raw)
    old_rows = old.pop("canonical_intents")
    new_rows = new.pop("canonical_intents")
    assert old == new and len(old_rows) == len(new_rows)
    changed = []
    for before, after in zip(old_rows, new_rows):
        names = {key for key in before.keys() | after.keys() if before.get(key) != after.get(key)}
        assert names <= {"intent_name", "description"}, (before["intent_code"], names)
        if names:
            changed.append(before["intent_code"])
    return old_rows, new_rows, changed, {"baseline_catalog": sha(old_raw), "candidate_catalog": sha(new_raw)}


def freeze_regression(args):
    """One existing test or capability example per canonical intent, by stable ID."""
    current, _, _, _ = catalog_pair()
    codes = {row["intent_code"] for row in current}
    selected = {}
    for row in sorted(read_trace(args.existing), key=lambda row: row["record_id"]):
        if row["label"] in codes:
            selected.setdefault(row["label"], {**row, "source_suite": "factory-accuracy-test"})
    for row in read(HERE / "option_desc_fin_regression_examples.json"):
        selected.setdefault(row["label"], {**row, "source_suite": "repository-existing"})
    assert set(selected) == codes, sorted(codes - set(selected))
    rows = [selected[code] for code in sorted(selected)]
    assert len({row["record_id"] for row in rows}) == len(rows)
    args.output.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8")
    print(f"{len(rows)} catalog codes, {dict(Counter(row['source_suite'] for row in rows))}")
    return 0


def run(args):
    payload = {"cases": []}
    if args.catalog_status:
        old, new, changed, _ = catalog_pair()
        payload["catalog_status"] = [[row["intent_code"], row["intent_name"], row["description"],
                                      after["intent_name"], after["description"]]
                                     for row, after in zip(old, new) if row["intent_code"] in changed]
    if args.questions or args.regression:
        old, new, changed, hashes = catalog_pair()
        if args.questions:
            cases = read(args.questions)
            assert len(cases) == len({row["question"] for row in cases})
            assert len({row["id"] for row in cases}) == len(cases)
            assert all(set(row) == {"id", "language", "question"} for row in cases)
            languages = Counter(row["language"] for row in cases)
            assert languages in ({"zh": 20, "en": 20, "es": 20}, {"it": 20})
            hashes["questions"] = sha(args.questions.read_bytes())
            cases = [dict(row, suite="blind") for row in cases]
        else:
            source = [json.loads(line) for line in args.regression.read_text(encoding="utf-8-sig").splitlines()]
            cases = [{"id": row["record_id"], "question": row["text"], "suite": "regression"} for row in source]
            assert len({row["id"] for row in cases}) == len(cases) > 0
            hashes["regression"] = sha(args.regression.read_bytes())
        for case in cases:
            case["first"] = ("baseline", "candidate")[int(sha(case["id"].encode())[-1], 16) % 2]
        if args.retry_from:
            prior = read_trace(args.retry_from)
            setups = [row for row in prior if row["kind"] == "setup"]
            assert len(setups) == 1 and setups[0]["input_hashes"] == hashes
            previous = {row["id"]: row for row in prior if row["kind"] in ("case", "error")}
            assert set(previous) == {case["id"] for case in cases}
            cases = [dict(case, previous=previous[case["id"]]) for case in cases if incomplete(previous[case["id"]])]
        if args.aa_from:
            assert args.regression and not args.retry_from
            prior = read_trace(args.aa_from)
            [setup] = [row for row in prior if row["kind"] == "setup"]
            assert setup["input_hashes"] == hashes
            previous = {row["id"]: row for row in prior if row["kind"] == "case"}
            assert set(previous) == {case["id"] for case in cases}
            cases = [dict(case, aa_reference=previous[case["id"]]) for case in cases]
            if args.aa_retry_from:
                first_aa = read_trace(args.aa_retry_from)
                [aa_setup] = [row for row in first_aa if row["kind"] == "setup"]
                assert aa_setup["input_hashes"] == hashes
                [spent] = [row["luna_tokens_reserved"] for row in first_aa if row["kind"] == "budget"]
                aa_rows = {row["id"]: row for row in first_aa if row["kind"] in ("case", "error")}
                assert set(aa_rows) == set(previous)
                cases = [dict(case, aa_previous=aa_rows[case["id"]]) for case in cases
                         if any(not aa_rows[case["id"]].get("choice", {}).get(model, {}).get("first")
                                for model in ("luna", "aliyun"))]
            if args.isolate_losses:
                assert not args.aa_retry_from
                diagnostic = read(args.isolate_losses)
                spent = diagnostic["budget"]["luna_tokens_reserved"]
                models_by_id = {}
                for loss in diagnostic["losses"]:
                    models_by_id.setdefault(loss["id"], []).append(loss["model"])
                cases = [dict(case, isolate_models=models_by_id[case["id"]]) for case in cases
                         if case["id"] in models_by_id]
        payload = dict(baseline=old, candidate=new, changed_codes=changed, input_hashes=hashes, cases=cases)
        if args.aa_from:
            payload["expected_components"] = next(row["components"] for row in prior if row["kind"] == "preflight")
            payload["aa_prior_luna_reservation"] = spent if args.aa_retry_from or args.isolate_losses else 0
            if args.diagnostic_luna_timeout:
                assert args.isolate_losses
                payload["diagnostic_luna_timeout"] = args.diagnostic_luna_timeout
    bootstrap = (
        "import io,json,sys; packet=json.load(sys.stdin); "
        "sys.stdin=io.StringIO(json.dumps(packet['payload'])); "
        "exec(compile(packet['script'], 'option_desc_fin_eval.py', 'exec'))"
    )
    command = f"cd {shlex.quote(REMOTE_ROOT)} && PYTHONDONTWRITEBYTECODE=1 venv-current/bin/python -c {shlex.quote(bootstrap)}"
    request = json.dumps({"script": (HERE / "option_desc_fin_eval.py").read_text(encoding="utf-8"),
                          "payload": payload}, ensure_ascii=True).encode()
    with args.output.open("wb") as output:
        result = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", args.host, command],
                                input=request, stdout=output, cwd=ROOT)
    return result.returncode


def score(args):
    expected = read(args.key) if args.key else [
        {"id": row["record_id"], "group": "regression", "expected": [row["label"]]}
        for row in map(json.loads, args.regression.read_text(encoding="utf-8-sig").splitlines())]
    source = read_trace(args.trace)
    setups = [row for row in source if row.get("kind") == "setup"]
    assert len(setups) == 1 and setups[0]["case_count"] == len(expected)
    assert setups[0]["read_only"]
    language_by_id = {}
    if args.key:
        assert args.questions is not None, "blind scoring requires the frozen question file"
        assert setups[0]["input_hashes"]["questions"] == sha(args.questions.read_bytes())
        language_by_id = {row["id"]: row["language"] for row in read(args.questions)}
        assert set(language_by_id) == {row["id"] for row in expected}
    if args.regression:
        assert setups[0]["input_hashes"]["regression"] == sha(args.regression.read_bytes())
    observations = [row for row in source if row.get("kind") in ("case", "error")]
    traces = {row["id"]: row for row in observations}
    assert len(traces) == len(observations) and set(traces) <= {row["id"] for row in expected}
    if args.retry:
        retry = read_trace(args.retry)
        retry_setups = [row for row in retry if row["kind"] == "setup"]
        assert len(retry_setups) == 1 and retry_setups[0]["input_hashes"] == setups[0]["input_hashes"]
        for row in (row for row in retry if row["kind"] == "case"):
            assert incomplete(traces[row["id"]])
            traces[row["id"]] = row
    tally, by_language, regressions, missing = Counter(), Counter(), [], []
    audited_option_sets = 0
    for row in expected:
        case_id = row["id"]
        arms = traces.get(case_id, {}).get("arms", {})
        group = row["group"]
        language = language_by_id.get(case_id)
        for arm in arms.values():
            if arm.get("aliyun", {}).get("first"):
                sent = arm["aliyun_order"]
                sources = arm["candidate_sources"]
                assert len(sent) >= 3 and len(sent) == len(set(sent)), case_id
                assert all(sources.get(code) for code in sent), case_id
                assert arm["aliyun"]["first"] in sent, (case_id, arm["aliyun"]["first"])
                audited_option_sets += 1
        for model in (("luna", "aliyun", "combo") if args.key else ("luna", "aliyun")):
            values = [first_choice(arms.get(arm, {}), model) for arm in ("baseline", "candidate")]
            tally[group, model, "total"] += 1
            by_language[language, group, model, "total"] += 1
            for index, arm in enumerate(("baseline", "candidate")):
                tally[group, model, arm] += values[index] in row["expected"]
                by_language[language, group, model, arm] += values[index] in row["expected"]
            if any(value is None for value in values):
                missing.append({"id": case_id, "language": language, "model": model, "first": values})
            if values[0] in row["expected"] and values[1] is not None and values[1] not in row["expected"]:
                regressions.append({"id": case_id, "language": language, "model": model, "group": group,
                                    "expected": row["expected"], "first": values})
    thresholds = {}
    if "zh" in language_by_id.values():
        statements = ("balance_sheet", "income_statement", "cash_flow_statement")
        for model in ("luna", "aliyun", "combo"):
            correct = sum(by_language["zh", group, model, "candidate"] for group in statements)
            total = sum(by_language["zh", group, model, "total"] for group in statements)
            thresholds[model] = {
                "statements_top1": [correct, total],
                "statements_at_least_90_percent": total > 0 and 10 * correct >= 9 * total,
                "other_categories_non_decreasing": all(
                    by_language["zh", group, model, "candidate"] >= by_language["zh", group, model, "baseline"]
                    for group in {row["group"] for row in expected} - set(statements)),
            }
    result = {"summary": {"/".join(key): value for key, value in sorted(tally.items())},
              "by_language": {"/".join(key): value for key, value in sorted(by_language.items()) if key[0]},
              "thresholds": thresholds, "regressions": regressions, "missing": missing, "observations": len(traces),
              "audited_aliyun_option_sets": audited_option_sets}
    args.output.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"{len(traces)}/{len(expected)} traced, {audited_option_sets} Aliyun option sets audited, "
          f"{len(missing)} model pairs incomplete, {len(regressions)} regressions")
    below_threshold = any(not (row["statements_at_least_90_percent"] and row["other_categories_non_decreasing"])
                          for row in thresholds.values())
    required_missing = any(row["language"] in ("zh", None) for row in missing)
    required_regressions = any(row["language"] in ("zh", None) for row in regressions)
    return 2 if required_missing else 1 if required_regressions or below_threshold else 0


def first_choice(arm, model):
    if model == "combo":
        combo = arm.get("combo")
        return (combo.get("intent") or "__NONE__") if combo is not None else None
    return arm.get(model, {}).get("first")


def read_trace(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def incomplete(row):
    return any(not row.get("arms", {}).get(arm, {}).get(model, {}).get("first")
               for arm in ("baseline", "candidate") for model in ("luna", "aliyun"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    freeze = sub.add_parser("freeze-regression")
    freeze.add_argument("--existing", type=Path, required=True)
    freeze.add_argument("--output", type=Path, required=True)
    runner = sub.add_parser("run")
    inputs = runner.add_mutually_exclusive_group()
    inputs.add_argument("--questions", type=Path)
    inputs.add_argument("--regression", type=Path)
    inputs.add_argument("--catalog-status", action="store_true")
    runner.add_argument("--host", required=True)
    runner.add_argument("--output", type=Path, required=True)
    runner.add_argument("--retry-from", type=Path)
    runner.add_argument("--aa-from", type=Path, help="replay baseline Choice with frozen options from the original A/B trace")
    runner.add_argument("--aa-retry-from", type=Path, help="resume missing Choices while carrying the first A/A budget")
    runner.add_argument("--isolate-losses", type=Path, help="replay B wording on A's fixed options for prior losses")
    runner.add_argument("--diagnostic-luna-timeout", type=float, choices=(8.0,),
                        help="allow a longer deadline only for timed-out B isolation diagnostics")
    scorer = sub.add_parser("score")
    keys = scorer.add_mutually_exclusive_group(required=True)
    keys.add_argument("--key", type=Path)
    keys.add_argument("--regression", type=Path)
    scorer.add_argument("--trace", type=Path, required=True)
    scorer.add_argument("--questions", type=Path)
    scorer.add_argument("--output", type=Path, required=True)
    scorer.add_argument("--retry", type=Path)
    args = parser.parse_args()
    return {"run": run, "score": score, "freeze-regression": freeze_regression}[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
