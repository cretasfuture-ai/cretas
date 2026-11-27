import copy
import json
import plistlib
import socket
import subprocess
import sys
import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.request import Request

import alerts
import model
import reads
import run
import schedule
from chain import DailyChain, DailyTransport, EXPAND, TENANT
from plan import InvalidPlan, unique_json, validate


HERE = Path(__file__).resolve().parent
FRIDAY = date(2026, 11, 27)
CATALOG = {"skus": ["礼盒"], "suppliers": ["供应商甲"], "customers": ["客户甲"], "packaging": "盒",
           "demand_kg": {"原料": 25, "盐": 0.25}, "event_targets": {"equipment": ["机台甲"], "attendance": ["员工甲"]}}


def valid_plan(day=FRIDAY, count=3):
    item = {"sku": "礼盒", "supplier": "供应商甲", "customer": "客户甲", "planned_boxes": 94,
            "yield_pct": 94, "sales_boxes": 94, "quality": {"finished_result": "PASS", "rejected_boxes": 2},
            "purchases": [{"material": "原料", "quantity": 26.25}, {"material": "盐", "quantity": 0.263},
                          {"material": "盒", "quantity": 99}]}
    return {"date": day.isoformat(), "batches": [copy.deepcopy(item) for _ in range(count)]}


class PlanTest(unittest.TestCase):
    def test_positive_weekday_weekend_and_selected_event(self):
        payload = valid_plan()
        payload["events"] = {"equipment": "机台甲"}
        self.assertEqual(validate(payload, FRIDAY, CATALOG), payload)
        saturday = date(2026, 11, 28)
        self.assertTrue(validate(valid_plan(saturday, 1), saturday, CATALOG))
        with self.assertRaisesRegex(InvalidPlan, "calendar bounds"):
            validate(valid_plan(saturday, 4), saturday, CATALOG)

    def test_malformed_output_and_duplicate_keys(self):
        with self.assertRaises(json.JSONDecodeError):
            unique_json("```json {} ```")
        with self.assertRaisesRegex(InvalidPlan, "duplicate JSON key"):
            unique_json('{"date":1,"date":2}')
        with self.assertRaisesRegex(InvalidPlan, "non-finite"):
            unique_json('{"date": NaN}')
        with self.assertRaisesRegex(InvalidPlan, "JSON Schema"):
            validate({"date": FRIDAY.isoformat(), "batches": []}, FRIDAY, CATALOG)

    def test_name_must_be_from_active_catalog(self):
        payload = valid_plan()
        payload["batches"][0]["customer"] = "未知客户"
        with self.assertRaisesRegex(InvalidPlan, "ineligible customer"):
            validate(payload, FRIDAY, CATALOG)
        payload = valid_plan()
        payload["events"] = {"attendance": "未知员工"}
        with self.assertRaisesRegex(InvalidPlan, "event target"):
            validate(payload, FRIDAY, CATALOG)

    def test_out_of_range_and_inconsistent_yields(self):
        for value, reason in ((97, "JSON Schema"), (95, "yield differs")):
            with self.subTest(value=value):
                payload = valid_plan()
                payload["batches"][0]["yield_pct"] = value
                with self.assertRaisesRegex(InvalidPlan, reason):
                    validate(payload, FRIDAY, CATALOG)

    def test_purchase_undercoverage_and_duplicate_material_are_rejected(self):
        payload = valid_plan()
        payload["batches"][0]["purchases"][0]["quantity"] = 26.249
        with self.assertRaisesRegex(InvalidPlan, "coverage"):
            validate(payload, FRIDAY, CATALOG)
        payload["batches"][0]["purchases"].append(payload["batches"][0]["purchases"][0])
        with self.assertRaisesRegex(InvalidPlan, "materials differ"):
            validate(payload, FRIDAY, CATALOG)

    def test_model_retries_twice_and_fails_closed(self):
        inference = Mock(return_value="not JSON")
        audit = []
        with self.assertRaisesRegex(model.ModelUnavailable, "three local attempts"):
            model.generate(FRIDAY, CATALOG, [], audit, list_tags=lambda: set(model.MODELS), infer=inference)
        self.assertEqual(inference.call_count, 3)
        self.assertEqual([item["outcome"] for item in audit], ["malformed JSON"] * 3)
        self.assertIn("malformed JSON", inference.call_args.args[1])

    def test_local_27b_failure_uses_14b_and_records_source(self):
        inference = Mock(side_effect=[model.ModelUnavailable("busy"), json.dumps(valid_plan())])
        audit = []
        result = model.generate(FRIDAY, CATALOG, [], audit, list_tags=lambda: set(model.MODELS), infer=inference)
        self.assertEqual(result, valid_plan())
        self.assertEqual([mark["tag"] for mark in audit], list(model.MODELS))
        self.assertEqual(audit[-1]["source"], "Aurora loopback Ollama")


class SafetyTest(unittest.TestCase):
    def test_bad_session_factory_clears_bearer(self):
        chain = DailyChain.__new__(DailyChain)
        chain.request = Mock(return_value={"username": "lsmdemo_admin", "factoryId": "F006", "role": "factory_super_admin"})
        with self.assertRaises(run.LoginUnavailable):
            chain.login()
        self.assertIsNone(chain.bearer)

    def test_api_gateway_rejects_ai_foreign_factory_and_no_id_before_send(self):
        chain = DailyChain.__new__(DailyChain)
        chain.bearer = "unit-test-token"
        chain.assert_write_day = Mock()
        chain.session = Mock()
        for path, body in ((TENANT + "/ai-intents/execute", {}), ("/api/mobile/F006/sales/orders", {}),
                           (TENANT + "/sales/orders", {"marker": {"factoryId": "F006"}})):
            with self.subTest(path=path), self.assertRaises(RuntimeError):
                chain.request("POST", path, body)
        chain.session.open.assert_not_called()

    def test_foreign_tenant_delta_fails_closed(self):
        before = {factory: {"sales_orders": 12} for factory in reads.OUTSIDE}
        after = copy.deepcopy(before)
        after["F006"]["sales_orders"] += 1
        status = {}
        with self.assertRaises(run.ScopeChanged):
            run.check_scope(before, after, status)
        self.assertEqual(status["outside_changes"], {"F006": {"sales_orders": 1}})

    def test_unknown_key_is_never_replayed(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            db = Mock()
            db.rows.return_value = [{"entity": "purchase", "id": "foreign-id", "key": "LSM-20261127-01"}]
            with self.assertRaisesRegex(run.NoSample, "historical mainline"):
                run.check_keys(db, directory, FRIDAY)
            (directory / "plan.json").touch()
            with self.assertRaisesRegex(RuntimeError, "durable checkpoint"):
                run.check_keys(db, directory, FRIDAY)

    def test_exact_pending_order_recovers_without_replay(self):
        owner = DailyChain.__new__(DailyChain)
        owner.key = "LSM-20261127-01"
        owner.actor = 42
        owner.business_date = FRIDAY.isoformat()
        owner.started = 1
        owner.db = Mock()
        owner.record_ids = Mock()
        owner.log = Mock()
        body = {"customerId": "C01", "requiredDeliveryDate": owner.business_date, "processingMode": "STANDARD_SALE",
                "materialSupplyMode": "FACTORY_SUPPLIED", "items": [{"productTypeId": "P01", "quantity": 90,
                    "sourceWarehouseCode": "WH-FG", "unit": "盒", "unitPrice": 30, "taxRate": 0}]}
        live = {**copy.deepcopy(body), "id": "SO01", "factoryId": "LSMDEMO", "createdBy": 42, "remark": owner.key,
                "orderDate": owner.business_date, "createdAt": "2026-11-27T23:00:00+08:00"}
        route = "/sales/orders"
        options = {"entity": "sales_order", "readback": route + "/{id}"}
        entry = {"fingerprint": EXPAND["request_fingerprint"](route, body), "status": "pending"}
        owner.chain = {"sales-order": entry}
        owner.get = Mock(return_value=live)
        owner.request = Mock()
        rows = [{"entity": "sale", "id": "SO01", "key": owner.key}]
        with patch("chain.key_owners", return_value=rows):
            live["items"][0]["quantity"] = 91
            with self.assertRaisesRegex(RuntimeError, "lines differ"):
                owner.mutation("sales-order", route, body, **options)
            live["items"][0]["quantity"] = 90
            self.assertEqual(owner.mutation("sales-order", route, body, **options), live)
        self.assertEqual(entry["status"], "confirmed")
        owner.request.assert_not_called()

    def test_closed_day_blocks_future_run_after_partial_commit(self):
        with tempfile.TemporaryDirectory() as temp:
            state = Path(temp)
            previous = state / "2026-11-26"
            chain = previous / "LSM-20261126-01"
            chain.mkdir(parents=True)
            (chain / "p2-created-ids.json").touch()
            with self.assertRaisesRegex(run.IncompleteDay, "2026-11-26"):
                run.check_prior_days(state, FRIDAY)
            (previous / "complete.json").touch()
            run.check_prior_days(state, FRIDAY)

    def test_voucher_commit_followed_by_transport_loss_recovers_without_repost(self):
        with tempfile.TemporaryDirectory() as temp:
            chain = DailyChain.__new__(DailyChain)
            chain.key = "LSM-20261127-01"
            chain.bearer = "unit-test-token"
            chain.execute = True
            chain.business_date = FRIDAY.isoformat()
            chain.chain = {}
            chain.state = {"chains": {chain.key: chain.chain}}
            chain.manifest = Path(temp) / "manifest.json"
            chain.log = Mock()
            route = "/finance/vouchers/V01/post"
            voucher = {"id": "V01", "status": "DRAFT", "voucherDate": FRIDAY.isoformat()}

            def commit_then_disconnect(*_):
                voucher["status"] = "POSTED"
                raise TimeoutError("response lost after simulated commit")

            chain.get = Mock(return_value=voucher)
            chain.request = Mock(side_effect=commit_then_disconnect)
            with self.assertRaises(TimeoutError):
                chain.mutation("post-SALE", route, {})
            self.assertEqual(json.loads(chain.manifest.read_text())["chains"][chain.key]["post-SALE"]["status"], "pending")
            self.assertEqual(chain.mutation("post-SALE", route, {}), voucher)
            chain.request.assert_called_once()
            chain.get.assert_called_once_with("/finance/vouchers/V01")

    def test_rollover_reads_implicit_open_period(self):
        chain = DailyChain.__new__(DailyChain)
        chain.day = date(2027, 1, 1)
        chain.get = Mock(return_value={"factoryId": "LSMDEMO", "status": "OPEN", "year": 2027, "month": 1, "period": None})
        chain.period_open()
        chain.get.assert_called_once_with("/finance/accounting-periods/status?year=2027&month=1")

    def test_signed_put_checks_write_window_before_transport(self):
        owner = Mock(spec=DailyChain)
        owner.assert_write_day.side_effect = RuntimeError("window closed")
        transport = DailyTransport(owner)
        with self.assertRaisesRegex(RuntimeError, "window closed"):
            transport.open(Request("https://example.invalid/object", method="PUT"), timeout=1)

    def test_rc2_status_sink_writes_and_echoes_same_run_id(self):
        with tempfile.TemporaryDirectory() as temp:
            status_path = Path(temp) / "status.json"
            status = {"factory_id": "LSMDEMO", "exit_code": 2, "run_id": "probe-receipt"}
            result = subprocess.run([sys.executable, "-c", alerts.REMOTE, str(status_path)],
                                    input=json.dumps(status).encode(), capture_output=True, check=True, timeout=15)
            self.assertEqual(result.stdout.decode().strip(), status["run_id"])
            self.assertEqual(json.loads(status_path.read_text()), status)

    def test_zero_or_wrong_fact_ids_are_rejected(self):
        db = Mock()
        db.rows.return_value = [{"count": 0, "ids": []}]
        with self.assertRaises(reads.EmptyFacts):
            reads.facts(db, FRIDAY, [42])
        db.rows.return_value = [{"count": 1, "ids": ["999"]}]
        with self.assertRaisesRegex(RuntimeError, "exact LSMDEMO batch ID"):
            reads.facts(db, FRIDAY, [42])
        response = {"count": 1, "ids": ["42"]}
        db.rows.return_value = [response]
        self.assertEqual(reads.facts(db, FRIDAY, [42]), response)

    def test_real_cli_model_listener_failure_appends_one_line_per_try(self):
        with tempfile.TemporaryDirectory() as temp, socket.socket() as reserved:
            reserved.bind(("127.0.0.1", 0))  # No listener accepts the connection.
            port = str(reserved.getsockname()[1])
            for _ in range(2):
                result = subprocess.run([sys.executable, str(HERE / "run.py"), "probe", "--local-probe", "--state", temp,
                                         "--probe-model-port", port], capture_output=True, check=False, timeout=15)
                self.assertEqual(result.returncode, 2, result.stderr.decode(errors="replace"))
            records = [json.loads(line) for line in (Path(temp) / "ledger.jsonl").read_text().splitlines()]
            self.assertEqual(len(records), 2)
            self.assertEqual(len({record["run_id"] for record in records}), 2)
            for record in records:
                self.assertEqual((record["exit_code"], record["chain_count"]), (2, 0))
                status = json.loads((Path(temp) / f"status-{record['run_id']}.json").read_text())
                self.assertEqual(status["reason"], "local model inventory unavailable")

    def test_plist_targets_shanghai_23_in_both_aurora_seasons(self):
        state = HERE / "state"
        job = plistlib.loads(plistlib.dumps(schedule.plist(sys.executable, HERE / "run.py", state)))
        self.assertEqual(job["ProgramArguments"][-1], "scheduled")
        self.assertEqual(job["StartCalendarInterval"], [{"Hour": 7, "Minute": 0}, {"Hour": 8, "Minute": 0}])
        for month, local_hour in ((1, 7), (7, 8)):
            event = schedule.next_trigger(datetime(2027, month, 5, 14, 59, tzinfo=timezone.utc))
            self.assertEqual(event.hour, 23)
            self.assertEqual(event.astimezone(schedule.AURORA).hour, local_hour)
            self.assertEqual(schedule.next_trigger(event), event.replace(day=6))


if __name__ == "__main__":
    unittest.main()
