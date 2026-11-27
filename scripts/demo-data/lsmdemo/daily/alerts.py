"""Pull the LSMDEMO job ledger and matching status over Aurora's existing SSH route."""

import argparse
import json
import re
import shlex
import subprocess
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo


LEDGER_FIELDS = ("run_id", "business_date", "batch_count", "chain_count", "elapsed_seconds",
                 "exit_code", "stage", "mode")


REMOTE = """
import json, re
from pathlib import Path

state = Path.home() / ".local/share/cretas-lsmdemo-daily"
ledger = [json.loads(line) for line in (state / "ledger.jsonl").read_text(encoding="utf-8").splitlines()]
row = ledger[-1]
run_id = row["run_id"]
if not re.fullmatch(r"[0-9a-f]{32}", run_id):
    raise ValueError("invalid run ID")
status = json.loads((state / f"status-{run_id}.json").read_text(encoding="utf-8"))
print(json.dumps({"ledger": ledger, "status": {key: status[key] for key in (*row, "factory_id", "reason") if key in status}}))
"""


def verify(snapshot, *, now=None):
    ledger, status = snapshot["ledger"], snapshot["status"]
    run_ids = set()
    for row in ledger:
        if (set(row) != set(LEDGER_FIELDS) or type(row["exit_code"]) is not int
                or row["exit_code"] not in (0, 1, 2) or not re.fullmatch(r"[0-9a-f]{32}", row["run_id"])
                or row["run_id"] in run_ids):
            raise ValueError("invalid Aurora ledger row")
        run_ids.add(row["run_id"])
    if (not ledger or status["factory_id"] != "LSMDEMO"
            or any(status[key] != ledger[-1][key] for key in LEDGER_FIELDS)):
        raise ValueError("Aurora status does not match the latest LSMDEMO ledger row")
    shanghai = ZoneInfo("Asia/Shanghai")
    today = (now or datetime.now(shanghai)).astimezone(shanghai).date()
    expected = today - timedelta(days=1)
    daily = next((row for row in reversed(ledger) if row["mode"] == "execute"), None)
    snapshot["daily_status"] = daily
    snapshot["expected_business_date"] = expected.isoformat()
    snapshot["daily_sample_missing"] = daily is None or not expected <= date.fromisoformat(daily["business_date"]) <= today
    return 2 if snapshot["daily_sample_missing"] else daily["exit_code"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--ssh", default="ssh")
    args = parser.parse_args()
    try:
        call = subprocess.run([args.ssh, "-o", "BatchMode=yes", "-o", "ConnectTimeout=8",
                               "-o", "StrictHostKeyChecking=yes", "aurora-mini-pomelox",
                               shlex.join(("/opt/homebrew/bin/python3", "-c", REMOTE))],
                              capture_output=True, check=True, timeout=25,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        snapshot = json.loads(call.stdout)
        rc = verify(snapshot)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        pending = args.output.with_suffix(".tmp")
        pending.write_text(json.dumps(snapshot, ensure_ascii=True) + "\n", encoding="utf-8")
        pending.replace(args.output)
        return rc
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        if sys.stderr is not None:
            print("Aurora LSMDEMO alert pull failed", file=sys.stderr)
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
