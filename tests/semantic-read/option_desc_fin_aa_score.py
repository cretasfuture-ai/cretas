"""Compare original A/B against a new A/A Choice replay on frozen options."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path


def read(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def cases(trace):
    return {row["id"]: row for row in trace if row["kind"] in ("case", "error")}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("ab", "ab-retry", "aa", "aa-retry", "input", "output"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    parser.add_argument("--isolate", type=Path, action="append", default=[])
    args = parser.parse_args()
    traces = [read(path) for path in (args.ab, args.ab_retry, args.aa, args.aa_retry)]
    setups = [next(row for row in trace if row["kind"] == "setup") for trace in traces]
    hashes = setups[0]["input_hashes"]
    assert all(row["input_hashes"] == hashes for row in setups)
    assert hashes["regression"] == hashlib.sha256(args.input.read_bytes()).hexdigest()
    ab, aa_first, aa_retry = cases(traces[0]) | cases(traces[1]), cases(traces[2]), cases(traces[3])
    aa = aa_first | {case_id: row for case_id, row in aa_retry.items() if row["kind"] == "case"}
    expected = {row["record_id"]: row["label"] for row in read(args.input)}
    assert len(expected) == 275 and set(expected) == set(ab) == set(aa)
    for case_id, row in aa_retry.items():
        original = aa_first[case_id]
        if original["kind"] == row["kind"] == "case":
            assert original["fingerprints"] == row["fingerprints"]
    tally, losses = {}, []
    for model in ("luna", "aliyun"):
        counts = Counter()
        for case_id, gold in expected.items():
            arms = ab[case_id]["arms"]
            a, b = (arms[arm][model].get("first") for arm in ("baseline", "candidate"))
            a2 = aa[case_id].get("choice", {}).get(model, {}).get("first")
            for comparison, value in (("aa", a2), ("ab", b)):
                if a is None or value is None:
                    counts[comparison + "_missing"] += 1
                    continue
                counts[comparison + "_complete"] += 1
                counts[comparison + "_top1_flips"] += a != value
                counts[comparison + "_accuracy_flips"] += (a == gold) != (value == gold)
                counts[comparison + "_hit_to_miss"] += a == gold and value != gold
            if a != gold or b in (gold, None):
                continue
            fingerprints = aa[case_id].get("fingerprints", {})
            left, right = (fingerprints.get(arm, {}) for arm in ("baseline", "candidate"))
            same_prompt = left[model] == right[model] if left and right else None
            same_candidates = arms["baseline"]["aliyun_order"] == arms["candidate"]["aliyun_order"]
            same_rerank_text = left["rerank_documents"] == right["rerank_documents"] if left and right else None
            if same_prompt:
                judgment = "noise_identical_choice"
            elif a2 is None:
                judgment = "missing_aa"
            elif a2 != gold:
                judgment = "aa_also_flips"
            elif same_candidates:
                judgment = "wording_only_choice_difference"
            else:
                judgment = "candidate_path_difference_unresolved"
            losses.append(dict(id=case_id, model=model, baseline=a, candidate=b, aa=a2,
                               same_prompt=same_prompt, same_candidates=same_candidates,
                               same_rerank_text=same_rerank_text, judgment=judgment))
        tally[model] = dict(counts)
    assert len(losses) == 22
    if args.isolate:
        isolation = {}
        for path in args.isolate:
            isolation_trace = read(path)
            [isolation_setup] = [row for row in isolation_trace if row["kind"] == "setup"]
            assert isolation_setup["input_hashes"] == hashes
            isolation.update(cases(isolation_trace))
            traces.append(isolation_trace)
        assert set(isolation) == {loss["id"] for loss in losses}
        for loss in losses:
            row = isolation[loss["id"]]
            model = loss["model"]
            assert row["fingerprints"] == aa[loss["id"]]["fingerprints"]
            result = row["choice"][model]
            fixed_b = result.get("first")
            if loss["same_prompt"]:
                judgment = "noise_identical_choice"
            elif loss["aa"] != loss["baseline"]:
                judgment = loss["judgment"]
            elif fixed_b is not None and fixed_b != loss["baseline"]:
                judgment = "wording_attributable"
            elif result.get("error") == "identical_prompt" or fixed_b == loss["baseline"]:
                judgment = "candidate_path_difference_unresolved" if not loss["same_candidates"] else "not_reproduced"
            else:
                judgment = "missing_isolation"
            loss.update(fixed_b=fixed_b, isolation_error=result.get("error"), judgment=judgment)
    budget = next(row for row in traces[-1] if row["kind"] == "budget")
    assert budget["reserved_usd"] <= 1.0
    report = dict(tally=tally, judgments=dict(Counter(row["judgment"] for row in losses)),
                  losses=losses, budget=budget)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(dict(tally=tally, judgments=report["judgments"], budget=budget)))


if __name__ == "__main__":
    main()
