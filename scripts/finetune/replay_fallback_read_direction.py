#!/usr/bin/env python3
"""Replay the read-direction guard on a fixed INTENT-ZH-ACCURACY round-one split.

The recording contains the final first choice and fallback stage, but omits the
other candidates and their scores. Replay can measure write heads sent to a
question. It cannot credit a recovered read candidate from an unrecorded list.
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
from ai.matcher.read_direction import READ_DIRECTION, guard_read_direction


def rows(path, split):
    with path.open(encoding="utf-8-sig") as stream:
        for line in stream:
            row = json.loads(line)
            if row["split"] == split:
                yield row


def key(row):
    return row["group"], row["id"], row["case"], row["utterance_sha256"]


def record_metrics(counts, row, first, mode):
    if row["codes"]:
        counts["first_total"] += 1
        counts["first_hit"] += first in row["codes"]
    if row["mode"] == "READ":
        counts["read_total"] += 1
        counts["read_to_write"] += mode == "WRITE"
    elif row["mode"] == "WRITE":
        counts["write_total"] += 1
        counts["write_to_read"] += mode == "READ"


def ratios(counts):
    return {
        "read_to_write": [counts["read_to_write"], counts["read_total"]],
        "write_to_read": [counts["write_to_read"], counts["write_total"]],
        "first_hit": [counts["first_hit"], counts["first_total"]],
    }


def replay(results, manifest, catalog_path, split):
    texts = {key(row): row["text"] for row in rows(manifest, split)}
    catalog = json.loads(catalog_path.read_text(encoding="utf-8-sig"))
    modes = {row["code"]: row["mode"] for row in catalog}
    # This frozen catalog exports a tool access mode, rather than DB sensitivity
    # and permissions. Express the recorded mode as a fixture for _is_write_row.
    by_code = {code: {"sensitivity_level": "HIGH" if mode == "WRITE" else "LOW"}
               for code, mode in modes.items()}
    before, after, coverage = Counter(), Counter(), Counter()
    changes = []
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
        record_metrics(before, row, first, old_mode)
        timing = observation["timing"]
        hop = timing.get("fallbackHop")
        if hop:
            coverage["fallback_scored"] += 1
        if hop and first and old_mode == "WRITE":
            act = timing.get("fallbackAct")
            # A write head cannot have returned NONE. The route holds it even if
            # the model called it EXECUTE. The gate runs for either disposition.
            outcome = "EXECUTE" if timing.get("fallbackWriteHeld") else "CLARIFY"
            recorded = FallbackDecision(
                hop=HOPS[hop - 1], outcome=outcome, intent=first, top=[first],
                act=None if act is None else DIALOGUE_ACTS[act],
            )
            guarded = guard_read_direction(recorded, query, by_code)
            if guarded.reason == READ_DIRECTION:
                if guarded.intent is not None or guarded.top:
                    raise AssertionError("replay invented an unrecorded candidate")
                changes.append({"case": row["case"], "id": row["id"], "before": first,
                                "gold_mode": row["mode"], "hop": hop})
                first = None
        record_metrics(after, row, first, modes.get(first))
    if not coverage["fallback_scored"] or seen != texts.keys():
        raise ValueError("missing fallback observations or unmatched split rows")
    return {
        "split": split,
        "window": "recorded round 1",
        "coverage": dict(coverage),
        "before": ratios(before),
        "after": ratios(after),
        "clarified_by_gold_mode": dict(Counter(change["gold_mode"] or "unlabeled" for change in changes)),
        "changes": changes,
        "input_sha256": {path.name: sha256(path.read_bytes()).hexdigest() for path in (results, manifest, catalog_path)},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results", required=True, type=Path)
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--catalog", required=True, type=Path)
    parser.add_argument("--split", required=True, choices=("dev", "holdout"))
    args = parser.parse_args()
    result = replay(args.results, args.manifest, args.catalog, args.split)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    before, after = result["before"], result["after"]
    return int(after["read_to_write"][0] >= before["read_to_write"][0]
               or after["write_to_read"][0] > before["write_to_read"][0])


if __name__ == "__main__":
    sys.exit(main())
