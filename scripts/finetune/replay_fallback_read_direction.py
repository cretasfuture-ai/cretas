#!/usr/bin/env python3
"""Replay the read-direction guard on a fixed INTENT-ZH-ACCURACY round-one split.

The recording contains the final first choice and fallback stage, but omits the
other candidates and their scores. Use a separate export of Java confirmation
modes and score against both the original evaluation catalog and reviewed
corrections. A recorded write remains first when the recording cannot supply a
related read. Count those possible conflicts without crediting a promotion.
"""
import argparse
import json
import sys
from collections import Counter
from hashlib import sha256
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend" / "python"))

from ai.matcher.decision import DIALOGUE_ACTS
from ai.matcher.fallback_combo import FallbackDecision, HOPS
from ai.matcher.read_direction import guard_read_direction, is_explicit_read


def rows(path, split):
    with path.open(encoding="utf-8-sig") as stream:
        for line in stream:
            row = json.loads(line)
            if row["split"] == split:
                yield row


def key(row):
    return row["group"], row["id"], row["case"], row["utterance_sha256"]


def record_metrics(counts, codes, gold_mode, first, mode):
    if codes:
        counts["first_total"] += 1
        counts["first_hit"] += first in codes
    if gold_mode == "READ":
        counts["read_total"] += 1
        counts["read_to_write"] += mode == "WRITE"
    elif gold_mode == "WRITE":
        counts["write_total"] += 1
        counts["write_to_read"] += mode == "READ"


def ratios(counts):
    return {
        "read_to_write": [counts["read_to_write"], counts["read_total"]],
        "write_to_read": [counts["write_to_read"], counts["write_total"]],
        "first_hit": [counts["first_hit"], counts["first_total"]],
    }


def corrected_gold_mode(row, old_modes, corrected_modes):
    codes = row["codes"]
    mode = row["mode"]
    # Change a direction label only when both catalogs agree within the entire
    # allowed answer set and the old label matched the old catalog.
    if codes and mode and {old_modes.get(code) for code in codes} == {mode}:
        corrected = {corrected_modes.get(code) for code in codes}
        if len(corrected) == 1:
            return next(iter(corrected))
    return mode


def replay(results, manifest, catalog_path, confirmation_modes_path, correction_codes, split):
    texts = {key(row): row["text"] for row in rows(manifest, split)}
    catalog = json.loads(catalog_path.read_text(encoding="utf-8-sig"))
    modes = {row["code"]: row["mode"] for row in catalog}
    product_modes = json.loads(confirmation_modes_path.read_text(encoding="utf-8-sig"))
    if not product_modes or set(product_modes.values()) - {"READ", "WRITE"}:
        raise ValueError("expected Java confirmation mode export keyed by intent code")
    corrections = {code: product_modes[code] for code in correction_codes}
    if any(code not in modes or mode == modes[code] for code, mode in corrections.items()):
        raise ValueError("correction code must have a changed mode in the recorded catalog")
    corrected_modes = modes | corrections
    by_code = {code: {"confirmation_mode": mode} for code, mode in product_modes.items()}
    before, after, old_before, old_after, coverage = (Counter() for _ in range(5))
    missing_alternatives = []
    seen = set()
    for row in rows(results, split):
        row_key = key(row)
        if row_key in seen:
            raise ValueError(f"duplicate recorded row {row_key}")
        seen.add(row_key)
        query = texts[row_key]
        coverage["items"] += 1
        round1 = row["round1"]
        if not round1 or not round1["observation"]["success"] or row["context"] or row["disagreement"]:
            continue
        coverage["scored_success"] += 1
        observation = round1["observation"]
        first, old_mode = observation["first"], observation["selected_mode"]
        if modes.get(first) != old_mode:
            raise ValueError(f"catalog/recording drift for {row['case']}: {first}")
        gold_mode = corrected_gold_mode(row, modes, corrected_modes)
        if gold_mode != row["mode"]:
            coverage["gold_modes_corrected"] += 1
        record_metrics(old_before, row["codes"], row["mode"], first, old_mode)
        record_metrics(before, row["codes"], gold_mode, first, corrected_modes.get(first))
        timing = observation["timing"]
        hop = timing.get("fallbackHop")
        if hop:
            coverage["fallback_scored"] += 1
        if hop and first:
            act = timing.get("fallbackAct")
            # A write head cannot have returned NONE. The route holds it even if
            # the model called it EXECUTE. The gate runs for either disposition.
            outcome = "EXECUTE" if timing.get("fallbackWriteHeld") else "CLARIFY"
            recorded = FallbackDecision(
                hop=HOPS[hop - 1], outcome=outcome, intent=first, top=[first],
                act=None if act is None else DIALOGUE_ACTS[act],
            )
            guarded = guard_read_direction(recorded, query, by_code)
            if guarded != recorded:
                raise AssertionError("guard changed a recorded decision without a related candidate")
            if product_modes.get(first) == "WRITE" and is_explicit_read(query):
                missing_alternatives.append({"case": row["case"], "id": row["id"], "first": first,
                                             "gold_mode": gold_mode, "old_gold_mode": row["mode"], "hop": hop})
            first = guarded.intent
        record_metrics(old_after, row["codes"], row["mode"], first, modes.get(first))
        record_metrics(after, row["codes"], gold_mode, first, corrected_modes.get(first))
    if not coverage["fallback_scored"] or seen != texts.keys():
        raise ValueError("missing fallback observations or unmatched split rows")
    return {
        "split": split,
        "window": "recorded round 1",
        "coverage": dict(coverage),
        "before": ratios(before),
        "after": ratios(after),
        "old_catalog": {"before": ratios(old_before), "after": ratios(old_after)},
        "catalog_corrections": {code: [modes[code], mode] for code, mode in corrections.items()},
        "unmeasured_promotions_by_gold_mode": dict(Counter(
            item["gold_mode"] or "unlabeled" for item in missing_alternatives
        )),
        "unmeasured_promotions": missing_alternatives,
        "input_sha256": {path.name: sha256(path.read_bytes()).hexdigest()
                         for path in (results, manifest, catalog_path, confirmation_modes_path)},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results", required=True, type=Path)
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--catalog", required=True, type=Path)
    parser.add_argument("--confirmation-modes", required=True, type=Path,
                        help="Frozen export of Java's write-confirmation modes by intent code")
    parser.add_argument("--correction-code", action="append", default=[],
                        help="Reviewed intent code to correct in evaluation using Java's exported mode")
    parser.add_argument("--split", required=True, choices=("dev", "holdout"))
    args = parser.parse_args()
    result = replay(args.results, args.manifest, args.catalog, args.confirmation_modes, args.correction_code, args.split)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    before, after = result["before"], result["after"]
    old_before, old_after = result["old_catalog"]["before"], result["old_catalog"]["after"]
    return int(not result["unmeasured_promotions"]
               or after["read_to_write"][0] > before["read_to_write"][0]
               or after["write_to_read"][0] > before["write_to_read"][0]
               or after["first_hit"][0] < before["first_hit"][0]
               or old_after["read_to_write"][0] > old_before["read_to_write"][0]
               or old_after["write_to_read"][0] > old_before["write_to_read"][0])


if __name__ == "__main__":
    sys.exit(main())
