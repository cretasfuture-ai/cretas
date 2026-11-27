import json
import runpy
import unittest
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.request import Request

from p2r3_db import ScopedDatabase
from p2r3_http import ScopedHttp


EXPANSION = runpy.run_path(str(Path(__file__).with_name("p2r3-expand.py")))


class ExpansionScheduleTest(unittest.TestCase):
    def test_closed_window_has_665_unique_chains(self):
        jobs = list(EXPANSION["lots"](EXPANSION["FIRST_DAY"], EXPANSION["LAST_DAY"]))
        self.assertEqual(665, len(jobs))
        self.assertEqual(len(jobs), len(set(jobs)))
        self.assertEqual({6: 104, 7: 131, 8: 104, 9: 104, 10: 128, 11: 94},
                         Counter(day.month for day, _ in jobs))
        self.assertEqual(1, jobs.count((EXPANSION["PILOT_DAY"], 1)))

    def test_persistent_transport_rejects_unknown_database_before_sending(self):
        transport = ScopedDatabase.__new__(ScopedDatabase)
        with self.assertRaisesRegex(ValueError, "Unsafe scoped psql arguments"):
            transport.rows("SELECT 1", database="another_db")

    def test_persistent_transport_rejects_unapproved_variable_shape(self):
        transport = ScopedDatabase.__new__(ScopedDatabase)
        with self.assertRaisesRegex(ValueError, "Unsafe scoped psql arguments"):
            transport.rows("SELECT 1", {"lot": "identifier' OR TRUE"})

    def test_delivery_collision_replay_refuses_existing_delivery(self):
        for existing in (0, 1):
            with self.subTest(existing=existing), TemporaryDirectory(prefix="lsmdemo-") as directory:
                actor = EXPANSION["Expansion"].__new__(EXPANSION["Expansion"])
                actor.directory = Path(directory)
                entry = {"status": "pending", "fingerprint": "f1"}
                actor.chain = {"delivery": entry}
                actor.state = {"chain": actor.chain}
                actor.manifest = actor.directory / "manifest.json"
                actor.log = lambda *args, **kwargs: None
                actor.query = lambda *args, **kwargs: [{"count": existing}]
                route = "/sales/deliveries"
                tenant = EXPANSION["PILOT"]["TENANT"]
                events = [
                    {"kind": "mutation_intent", "step": "delivery", "fingerprint": "f1"},
                    {"kind": "http_rejected", "status": 409, "method": "POST", "path": tenant + route,
                     "message": "数据已存在，请勿重复提交", "at": "2026-11-27T04:00:00Z"},
                    {"kind": "preflight"},
                ]
                (actor.directory / "p2r2-execution.jsonl").write_text(
                    "\n".join(json.dumps(row) for row in events), encoding="utf-8")
                payload = {"salesOrderId": "approved-sale", "idempotencyKey": "recorded-key"}
                if existing:
                    with self.assertRaisesRegex(RuntimeError, "A delivery exists"):
                        actor.reconcile_delivery_collision(entry, route, payload)
                    self.assertIn("delivery", actor.chain)
                else:
                    actor.reconcile_delivery_collision(entry, route, payload)
                    self.assertNotIn("delivery", actor.chain)
                    self.assertEqual(409, actor.state["resolved_rejections"][0]["http_status"])

    def test_reused_https_never_replays_an_interrupted_write(self):
        gateway = ScopedHttp("https://example.test", None)
        gateway.send = Mock(side_effect=OSError("interrupted"))
        with self.assertRaisesRegex(OSError, "interrupted"):
            gateway.open(Request("https://example.test/write", data=b"{}", method="POST"), timeout=2)
        self.assertEqual(1, gateway.send.call_count)

    def test_reused_https_can_refresh_a_read_only_connection(self):
        gateway = ScopedHttp("https://example.test", None)
        response = SimpleNamespace(status=200)
        gateway.send = Mock(side_effect=[OSError("interrupted"), response])
        self.assertIs(response, gateway.open(Request("https://example.test/read"), timeout=2))
        self.assertEqual(2, gateway.send.call_count)
