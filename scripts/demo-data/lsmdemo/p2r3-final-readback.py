"""Compare the scoped demo cohort with the final main/SmartBI readbacks."""

import argparse
import json
import subprocess
from collections import Counter
from decimal import Decimal
from pathlib import Path
from statistics import median
from calendar import monthrange
import runpy


HERE = Path(__file__).resolve().parent
EXPAND = runpy.run_path(str(HERE / "p2r3-expand.py"))
PILOT = EXPAND["PILOT"]
require = PILOT["require"]
save = PILOT["atomically_write"]


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def run_psql(database, filename, started=None):
    require(database in {"cretas_prod_db", "smartbi_prod_db"}, "Unexpected readback database")
    remote = f"sudo -u postgres psql -X -qAt -d {database} -f -"
    if started is not None:
        remote += f" -v started={int(started)}"
    result = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", PILOT["DB_HOST"], remote],
                            input=(HERE / filename).read_bytes(), capture_output=True, check=True, timeout=35)
    return [json.loads(line, parse_float=Decimal) for line in result.stdout.decode("utf-8").splitlines() if line]


def summarize_month(directory, month, accepted, actor):
    date_prefix = f"2026-{month:02d}"
    before = read_json(directory / f"p2r3-month-{date_prefix}.json")
    cohort = [row for row in accepted if row["day"][:7] == date_prefix]
    require(len(cohort) == before["chains"], "Monthly cohort does not match the month acceptance record")
    period = actor.get(f"/finance/accounting-periods/2026/{month}")
    require(period["id"] == before["period_after"]["id"] and period["status"] == before["period_after"]["status"],
            "Activity changed the accepted month period")
    ar = sum(Decimal(row["ar"]) for row in cohort)
    ap = sum(Decimal(row["ap"]) for row in cohort)
    debit = sum(Decimal(voucher["debit"]) for row in cohort for voucher in row["vouchers"])
    credit = sum(Decimal(voucher["credit"]) for row in cohort for voucher in row["vouchers"])
    require((ar, ap, debit, credit) == (Decimal(before["ar"]), Decimal(before["ap"]), ar + ap, ar + ap),
            "Final monthly voucher or AR/AP sums do not balance")
    last_day = min(monthrange(2026, month)[1], 27 if month == 11 else 31)
    dates = f"startDate={date_prefix}-01&endDate={date_prefix}-{last_day:02d}"
    inventory = actor.get(f"/inventory/ledger?{dates}")
    pieces = {"openingQty": 1, "inboundQty": 1, "outboundProductionQty": -1, "outboundSalesQty": -1,
              "transferInQty": 1, "transferOutQty": -1, "adjustQty": 1, "sampleConsumptionQty": -1}
    mismatches = []
    for row in inventory["lines"]:
        amount = sum(Decimal(str(row.get(field) or 0)) * sign for field, sign in pieces.items())
        if (amount - Decimal(str(row["closingQty"]))).copy_abs() > Decimal("0.000001"):
            mismatches.append({"material": row["materialTypeId"], "unit": row["unit"], "expected": str(amount),
                               "reported": str(row["closingQty"])})
    return {"month": date_prefix, "chain_count": len(cohort), "ar": str(ar), "ap": str(ap), "debit": str(debit),
            "credit": str(credit), "accounting_period": period["status"], "inventory_ledger_lines": len(inventory["lines"]),
            "inventory_mismatches": mismatches, "etl": before["etl"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--final-etl", choices=["LSMDEMO-P2R3"])
    args = parser.parse_args()
    root = args.directory
    day = EXPAND["LAST_DAY"]
    EXPAND["expansion_gate"](root)
    schedule = list(EXPAND["lots"](EXPAND["FIRST_DAY"], day))
    pilot = read_json(root / "p2r3-pilot-acceptance.json")
    entries = [{"key": "LSM-20260602-01", "day": "2026-06-02", "packs": 93, "product_yield_percentage": "100",
                "ar": pilot["transactions"]["AR_INVOICE"]["amount"], "ap": pilot["transactions"]["AP_INVOICE"]["amount"],
                "vouchers": pilot["vouchers"]}]
    for date, ordinal in schedule:
        key = f"LSM-{date:%Y%m%d}-{ordinal:02d}"
        if key == "LSM-20260602-01":
            continue
        result = read_json(root / "p2r3-chains" / key / "reconciled.json")
        require(result["key"] == key and result["other_factory_modules"] == 31, f"Unreconciled scope at {key}")
        entries.append(result)
    require(650 <= len(entries) <= 750 and len({row["key"] for row in entries}) == len(entries),
            "Unique production cohort differs from target")
    actor = EXPAND["Expansion"](root, *schedule[-1])
    actor.login()
    if args.final_etl:
        full_etl = actor.refresh_etl("final-full-etl")
    else:
        full_etl = actor.chain.get("final-full-etl")
    main_db = run_psql("cretas_prod_db", "p2-preflight.sql")
    smartbi = run_psql("smartbi_prod_db", "p2-preflight.sql")
    llm = run_psql("smartbi_prod_db", "p2r2-side-effects.sql", actor.started)
    require(len(llm) == 1 and llm[0]["count"] == 0, "LLM usage is nonzero or unverified")
    effects = PILOT["sql_rows"]("""BEGIN READ ONLY;
        SELECT jsonb_build_object('notification_rows', (SELECT count(*) FROM public.notify_logs
            WHERE factory_id = 'LSMDEMO' AND sent_at >= to_timestamp(:'started'::bigint)),
            'new_audit_rows', (SELECT count(*) FROM public.operation_logs
            WHERE factory_id = 'LSMDEMO' AND created_at >= to_timestamp(:'started'::bigint)));
        ROLLBACK;""", {"started": actor.started})[0]
    require(effects["notification_rows"] == 0 and effects["new_audit_rows"] > 0, "Notification or audit control failed")
    report = {"chain_count": len(entries), "shipped_boxes": sum(row["packs"] for row in entries),
              "monthly": [summarize_month(root, month, entries, actor) for month in range(6, 12)],
              "main_db": main_db, "smartbi": smartbi, "llm": llm, "effects": effects, "final_etl": full_etl,
              "visible_business_names": run_psql("cretas_prod_db", "p2r3-cleanup-readback.sql"),
              "legacy_accounting": run_psql("cretas_prod_db", "p2r3-legacy-accounting-readback.sql")}
    read_month_facts = runpy.run_path(str(HERE / "p2r3-month-facts.py"))["read_month"]
    with EXPAND["ScopedDatabase"](PILOT["DB_HOST"]) as db:
        for month, summary in zip(range(6, 12), report["monthly"]):
            summary["facts"] = read_month_facts(root, month, db)
    observed = [Decimal(row.get("product_yield_percentage", "100")) for row in entries]
    report["yield"] = {"min": min(observed), "median": median(observed), "max": max(observed),
                       "exact_80": observed.count(80), "exact_100": observed.count(100),
                       "by_defect_count": Counter(row.get("defect_quantity", 0) for row in entries)}
    save(root / "p2r3-final-readback.json", json.loads(json.dumps(report, default=str)))
    print(json.dumps({"chain_count": report["chain_count"], "yield": report["yield"], "monthly": report["monthly"]},
                     ensure_ascii=True, default=str))


if __name__ == "__main__":
    main()
