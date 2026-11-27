"""Adapt the verified P2R3 business APIs to same-day synthetic plans."""

import json
import re
import runpy
import shlex
import subprocess
import sys
from collections import defaultdict
from datetime import datetime, time
from decimal import Decimal
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, build_opener, ProxyHandler
from zoneinfo import ZoneInfo

from plan import demand_for
from reads import key_owners, read


PARENT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PARENT))
EXPAND = runpy.run_path(str(PARENT / "p2r3-expand.py"))
PILOT = EXPAND["PILOT"]
AUTH = "/api/mobile/auth"
FACTORY, TENANT, ORIGIN = (PILOT[key] for key in ("FACTORY", "TENANT", "ORIGIN"))
save, require = (PILOT[key] for key in ("atomically_write", "require"))
verify_balances = EXPAND["verify_balances"]
verify_issued_lots = EXPAND["verify_issued_lots"]
SAFE_REJECTIONS = {"数据已存在，请勿重复提交", "确认收货前必须上传供应商供货单或收货凭证"}
ID_PART = r"[A-Za-z0-9_-]+"
WRITES = {
    "POST": re.compile("|".join((
        r"/sales/orders", rf"/sales/orders/{ID_PART}/confirm", r"/purchase/orders",
        rf"/purchase/orders/{ID_PART}/submit", r"/warehouse/receiving/receipts",
        rf"/warehouse/receiving/receipts/{ID_PART}/confirm", r"/attachments(?:/upload-url)?",
        r"/production-plans/batch-from-so", rf"/production-plans/{ID_PART}/(?:create-batch|settle|warehouse-receipt)",
        rf"/production-plans/{ID_PART}/cancel\?reason=LSMDEMO-(?:pilot|history)-duplicate",
        rf"/production-plans/{ID_PART}/process-sheet/row/submit", r"/material-requisitions/generate",
        rf"/processing/batches/{ID_PART}/quality-inspections", r"/sales/deliveries",
        rf"/sales/deliveries/{ID_PART}/(?:shipments|signature)", rf"/sales-deliveries/items/{ID_PART}/batch-allocations",
        rf"/warehouse/deliveries/{ID_PART}/confirm", rf"/finance/vouchers/{ID_PART}/post", r"/equipment-alerts",
    ))),
    "PUT": re.compile(rf"/material-requisitions/{ID_PART}/(?:start-picking|confirm-picking|transfer|receive)"),
}


class LoginUnavailable(RuntimeError):
    pass


class DailyTransport(EXPAND["ScopedHttp"]):
    def __init__(self, owner):
        super().__init__(ORIGIN, build_opener(ProxyHandler({}), PILOT["PREFLIGHT"]["NoRedirects"]()))
        self.owner = owner

    def open(self, request, timeout):
        if request.get_method() != "GET" and urlsplit(request.full_url).netloc != self.origin:
            self.owner.assert_write_day()
        return super().open(request, timeout)


class DailyChain(EXPAND["Expansion"]):
    def __init__(self, directory, day, ordinal, db, clock, master, *, execute=True):
        self.directory = directory
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.master = master
        self.business_date = day.isoformat()
        self.day = day
        self.ordinal = ordinal
        self.key = f"LSM-{day:%Y%m%d}-{ordinal:02d}"
        self.execute = execute
        self.db = db
        self.query = db.rows
        self.started = int(clock["started"])
        self.session = DailyTransport(self)
        self.bearer = None
        self.manifest = directory / "p2-created-ids.json"
        state = {"factory_id": FACTORY, "key": self.key, "started": self.started, "ids": [], "chains": {}}
        self.state = json.loads(self.manifest.read_text(encoding="utf-8")) if self.manifest.exists() else state
        require(self.state["factory_id"] == FACTORY and self.state["key"] == self.key, "Daily checkpoint scope mismatch")
        self.started = self.state["started"]
        self.chain = self.state["chains"].setdefault(self.key, {})

    def log(self, kind, **values):
        # Keep the fields consumed by the P2R3 collision recovery. The daily
        # ledger separately records counts, source IDs and reconciliation.
        fields = ("step", "method", "path", "fingerprint", "status", "message", "factory_id", "user_id", "role")
        if kind == "authenticated_factory_user":
            self.actor = int(values["user_id"])
        super().log(kind, **{key: values[key] for key in fields if key in values})

    def request(self, method, path, body=None):
        login = method == "POST" and path == AUTH + "/unified-login"
        me = method == "GET" and path == AUTH + "/me"
        business = path.startswith(TENANT + "/")
        require(login or self.bearer and (me or business), "Request lacks LSMDEMO scope or a login")
        require(".." not in path and "\\" not in path and "%" not in path, "Unsafe API path")
        headers = {"Accept": "application/json"}
        if self.bearer and not login:
            headers["Authorization"] = "Bearer " + self.bearer
        if method != "GET" and business:
            self.assert_write_day()
            require(method in WRITES and WRITES[method].fullmatch(path[len(TENANT):]), "Mutation outside the daily API allowlist")
        if body is not None:
            PILOT["sanity_check_tenant"](body)
            headers["Content-Type"] = "application/json"
        payload = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
        req = Request(ORIGIN + path, method=method, headers=headers, data=payload)
        try:
            with self.session.open(req, timeout=30) as response:
                status, result = response.status, json.load(response)
        except HTTPError as error:
            with error:
                status = error.code
                try:
                    result = json.load(error)
                except (ValueError, OSError):
                    result = {}
        require(isinstance(result, dict), "API did not return its expected envelope")
        if status != 200 or result.get("success") is not True:
            message = result.get("message")
            self.log("http_rejected", method=method, path=path, status=status,
                     message=message if isinstance(message, str) and message in SAFE_REJECTIONS else None)
            raise RuntimeError(f"{method} {path} returned {status} / API_ERROR")
        return result.get("data")

    def login(self, username=PILOT["USER"], role="factory_super_admin", password_var="LSMDEMO_PREFLIGHT_PASSWORD"):
        try:
            super().login(username, role, password_var)
        except Exception:
            self.bearer = None
            raise LoginUnavailable("live login or LSMDEMO factory-user proof failed") from None

    def assert_write_day(self):
        now = datetime.now(ZoneInfo("Asia/Shanghai"))
        require(self.execute and now.date() == self.day and now.time() < time(23, 56),
                "Same-day mutation window expired")

    def smartbi(self, trigger=False):
        if trigger:
            self.assert_write_day()
        return super().smartbi(trigger)

    def preflight(self):
        keys = PILOT["MASTER_VARS"]
        rows = self.query((PARENT / "p2r2-pilot-preflight.sql").read_text(encoding="utf-8"),
                          {key: self.master[value] for key, value in keys.items()})
        observed = {row["type"]: row["id"] for row in rows if row["kind"] == "master"}
        require(observed == {key: self.master[value] for key, value in keys.items() if key != "workflow"},
                "Pinned master ID no longer belongs to the active LSMDEMO tenant")
        revision, = [row for row in rows if row["kind"] == "workflow_revision"]
        require(revision["status"] == "PUBLISHED" and revision["complete"] and revision["process_count"] == 6,
                "Published six-step workflow unavailable")
        self.bom, = [row for row in rows if row["kind"] == "bom"]
        recipe = self.bom["recipe"]
        require((recipe["workflow_revision_id"], recipe["status"], recipe["unit"], recipe["net_content"], recipe["net_unit"])
                == (self.master["workflowRevisionId"], "ACTIVE", "盒", 250, "g"), "BOM no longer matches the verified profile")
        self.materials = {row["id"]: row for row in rows if row["kind"] == "material"}
        relations = defaultdict(set)
        for row in rows:
            if row["kind"] == "supplier_relation" and row["active"] and row["supplier_name"].startswith("演示·"):
                relations[row["supplier_id"]].add(row["material_id"])
        self.supplier_ids = {ident for ident, materials in relations.items() if materials >= self.materials.keys()}
        require(self.supplier_ids, "No active synthetic supplier covers the verified BOM")
        self.supplier = self.master["supplierId"]
        require(self.ordinal == 0 or self.supplier in self.supplier_ids, "Selected supplier no longer covers the verified BOM")
        self.workflows = [row["workflow"] for row in rows if row["kind"] == "approval"
                          and row["workflow"]["enabled"] and row["workflow"]["publish_status"] == "published"]
        require(not any(row["kind"] == "trigger_chain" and row["chain"]["enabled"] for row in rows), "An enabled trigger chain is in scope")
        require(not any(w["decision_type"] in {"PURCHASE_ORDER", "PURCHASE_ORDER_APPROVAL"} for w in self.workflows),
                "Purchase approval route changed")
        self.warehouse, = [row for row in rows if row["kind"] == "warehouse" and row["code"] == "WH-FG"]

    def period_open(self):
        period = self.get(f"/finance/accounting-periods/status?year={self.day.year}&month={self.day.month}")
        require((period["status"], period["factoryId"], period["year"], period["month"])
                == ("OPEN", FACTORY, self.day.year, self.day.month), "The current accounting period must already be open")

    def supplier_inputs(self):
        _, price, purchases = self.make_input()
        return price, purchases

    def mutation(self, step, path, body, **options):
        entry = self.chain.get(step)
        if step == "process-6" and not entry:
            self.observe_packaging_candidate(self.workshop)
        if entry and entry["status"] == "pending":
            if step in {"sales-order", "purchase-order"}:
                return self.recover_order(step, path, body, entry, options)
            if step.startswith("post-") and re.fullmatch(rf"/finance/vouchers/{ID_PART}/post", path):
                return self.recover_posted_voucher(path, body, entry)
        return super().mutation(step, path, body, **options)

    def recover_posted_voucher(self, path, body, entry):
        require(body == {} and entry["fingerprint"] == EXPAND["request_fingerprint"](path, body),
                "Pending voucher payload changed")
        live = self.get(path.removesuffix("/post"))
        require(live["id"] == path.split("/")[-2] and live["status"] == "POSTED" and live["voucherDate"] == self.business_date,
                "Pending voucher is not the exact posted daily voucher. Do not replay.")
        entry.update(status="confirmed", result=live)
        save(self.manifest, self.state)
        self.log("pending_voucher_recovered", path=path, status="confirmed")
        return live

    def recover_order(self, step, path, body, entry, options):
        require(entry["fingerprint"] == EXPAND["request_fingerprint"](path, body), "Pending order payload changed")
        kind = "sale" if step == "sales-order" else "purchase"
        candidates = [row["id"] for row in key_owners(self.db, self.key)
                      if row["entity"] == kind and row["key"] == self.key]
        require(len(candidates) == 1 and entry.get("returned_id", candidates[0]) == candidates[0],
                "Pending order has no unique matching server ID. Do not replay.")
        ident = candidates[0]
        live = self.get(options["readback"].format(id=ident))
        header = ("customerId", "requiredDeliveryDate", "processingMode", "materialSupplyMode") if kind == "sale" else (
            "supplierId", "expectedDeliveryDate", "purchaseType", "salesOrderId")
        require(live["id"] == ident and live["factoryId"] == FACTORY and live["createdBy"] == self.actor
                and live["remark"] == self.key and live["orderDate"] == self.business_date
                and datetime.fromisoformat(live["createdAt"]).timestamp() >= self.started
                and all(live[field] == body[field] for field in header), "Pending order header differs from the exact request")
        fields = (("productTypeId", "sourceWarehouseCode") if kind == "sale" else
                  ("materialTypeId", "supplierMaterialId", "purchasePackagingSpecId")) + ("unit",)

        def lines(document):
            return sorted((tuple(str(row.get(field) or "") for field in fields),
                           tuple(Decimal(str(row[field])) for field in ("quantity", "unitPrice", "taxRate")))
                          for row in document["items"])

        require(lines(live) == lines(body), "Pending order lines differ from the exact request")
        entry.update(status="confirmed", returned_id=ident, result=live)
        self.record_ids(options["entity"], [ident])
        self.log("pending_order_recovered", step=step, path=path, status="confirmed")
        return live

    def reconcile_report_sources(self, report, plan, workshop):
        # Parent method may repair historical wrong-lot allocations with SQL.
        # Daily reports fail on that condition, leaving the source IDs for review.
        return report

    def observe_packaging_candidate(self, workshop):
        packaging = workshop[self.master["packagingId"]]
        lot = self.get(f"/material-batches/{packaging['id']}")
        rows = read(self.db, """
            SELECT jsonb_build_object('id', m.id, 'unit', m.quantity_unit,
                'available', m.receipt_quantity - m.used_quantity - m.reserved_quantity - coalesce(pending.quantity, 0))
            FROM public.material_batches m
            LEFT JOIN LATERAL (
                SELECT sum(a.quantity) AS quantity FROM public.production_input_allocations a
                JOIN public.process_sheet_rows r ON r.id = a.process_sheet_row_id AND r.factory_id = a.factory_id
                WHERE a.factory_id = 'LSMDEMO' AND a.material_batch_id = m.id AND a.deleted_at IS NULL
                  AND r.deleted_at IS NULL AND r.submission_status = 'SUBMITTED' AND r.interim_settled_at IS NULL
            ) pending ON true
            WHERE m.factory_id = 'LSMDEMO' AND m.deleted_at IS NULL
              AND material_type_id = :'material' AND warehouse_id = :'warehouse' AND status = 'AVAILABLE'
              AND receipt_quantity > used_quantity + reserved_quantity
              AND (expire_date IS NULL OR expire_date >= current_date)
              AND source_doc_type IS DISTINCT FROM 'PRODUCTION_BATCH'
              AND (ownership IS NULL OR ownership = 'COMPANY_OWNED')
            ORDER BY expire_date NULLS LAST, created_at, m.id LIMIT 1;
        """, {"material": self.master["packagingId"], "warehouse": lot["warehouseId"]})
        require(len(rows) == 1 and rows[0]["id"] == packaging["id"] and rows[0]["unit"] == packaging["unit"]
                and rows[0]["available"] >= packaging["qty"],
                "FEFO would select packaging outside the new requisition. Stop before report.")

    def chain_ids(self):
        steps = {"sale": "sales-order", "purchase": "purchase-order", "receipt": "receipt",
                 "parent": "delivery", "child": "shipment", "plan": "plan"}
        params = {key: self.chain[step]["returned_id"] for key, step in steps.items()}
        finished = self.chain["warehouse-in"]["result"]
        return dict(params, settlement=finished["settlementId"], finished=finished["finishedGoodsBatchId"],
                    quality=self.chain["quality-inspection"]["result"]["inspection"]["id"], started=self.started)

    def verify_chain(self, packs, issue, purchased, *, posted):
        rows = self.read_chain("posted" if posted else "before-post")
        ids = self.chain_ids()
        vouchers, issued, balances = verify_balances(rows, ids, self.business_date, Decimal(packs),
                                                     self.master["materialId"], self.master["packagingId"])
        verify_issued_lots(rows, self.business_date)
        by_kind = {kind: [row for row in rows if row["kind"] == kind] for kind in {row["kind"] for row in rows}}
        dates = {"plan": "batch_date", "receipt": "date", "sale": "order_date", "quality": "inspection_date",
                 "process_sheet_row": "business_date", "finished": "production_date", "report": "report_date",
                 "ar_ap": "transaction_date", "raw_lot": "inbound_date", "workshop_lot": "inbound_date"}
        require(all(by_kind.get(kind) and all(row[field] == self.business_date for row in by_kind[kind])
                    for kind, field in dates.items()), "Source business date differs from the daily plan")
        require(len(by_kind["process_sheet_row"]) == len(by_kind["report"]) == 6, "Missing the six production reports")
        require(by_kind["quality"][0]["result"] == "PASS", "Finished quality lot did not pass")
        require(all(datetime.fromisoformat(row["start_time"]).date() == self.day for row in by_kind["batch"]),
                "Production batch timestamp falls outside the daily plan")
        require(all(issued[ident] == issue[ident] for ident in issued), "Workshop material quantity differs from plan")
        raw_lots = {row["material_id"]: row for row in by_kind["raw_lot"]}
        require(len(raw_lots) == len(by_kind["raw_lot"]) and raw_lots.keys() == purchased.keys(), "Wrong receipt lot set")
        require(all(row["received"] == purchased[ident] and row["used"] == issued.get(ident, 0) and row["reserved"] == 0
                    for ident, row in raw_lots.items()), "New receipt stock does not conserve")
        require(all(row["reserved"] == 0 for row in by_kind["workshop_lot"]), "Workshop issuance left reserved inventory")
        require(not by_kind["side_effects"][0]["notifications_by_channel"], "Unexpected Cretas notification")
        if posted:
            require(all(row["status"] == "POSTED" for row in vouchers), "Finance vouchers were not posted")
        batch = self.chain["batch"]["returned_id"]
        return {"key": self.key, "batch": batch, "packs": packs, "ar": str(balances["AR_INVOICE"]["amount"]),
                "ap": str(balances["AP_INVOICE"]["amount"]), "ids": ids,
                "counts": {kind: len(items) for kind, items in by_kind.items()}, "vouchers": vouchers}

    def execute_plan(self, plan, catalog, mapping):
        self.preflight()
        self.period_open()
        # Validate both actors before the first business mutation.
        self.login("lsmdemo_quality_insp", "quality_inspector", "LSMDEMO_QUALITY_PASSWORD")
        self.login()
        packs = plan["planned_boxes"]
        price, purchases = self.supplier_inputs()
        require(price * packs < 5000, "Sales approval threshold would be exceeded")
        material_ids = mapping["material"]
        issue = {material_ids[name]: qty for name, qty in demand_for(packs, catalog).items()}
        ordered = {material_ids[item["material"]]: Decimal(str(item["quantity"])) for item in plan["purchases"]}
        for item in purchases:
            item["quantity"] = float(ordered[item["materialTypeId"]])
        defects = plan["quality"]["rejected_boxes"]
        complete = self.directory / "reconciled.json"
        if not complete.exists():
            self.purchase_contract(purchases)
            sale, _, receipt = self.sales_and_purchase(packs, price, purchases)
            production, _, workflow = self.plan_and_batch(sale, packs)
            _, workshop = self.get_requisition(production, receipt, purchases, {key: float(value) for key, value in issue.items()})
            self.workshop = workshop
            if "process-6" not in self.chain:
                self.observe_packaging_candidate(workshop)
            output = self.report_processes(production, workflow, workshop, packs)
            received, form = self.finish_production(production, output, packs, defects)
            self.inspect_quality(form)
            self.ship_goods(sale, received, packs, price)
            self.reconcile_automatic_plan()
            for voucher in self.verify_chain(packs, issue, ordered, posted=False)["vouchers"]:
                path = f"/finance/vouchers/{voucher['id']}"
                self.mutation(f"post-{voucher['source_type']}", path + "/post", {})
        result = self.verify_chain(packs, issue, ordered, posted=True)
        raw_to_net = Decimal(packs) * 25 / issue[self.master["materialId"]]
        require(raw_to_net == plan["yield_pct"], "Read-back raw-to-net yield differs from the validated plan")
        output_id = self.chain["process-6"]["result"]["batchId"]
        result.update(raw_to_net_yield_pct=str(raw_to_net), rejected_boxes=defects,
                      good_box_yield_pct=self.verify_yield(output_id, packs, defects))
        save(complete, json.loads(json.dumps(result, default=str)))
        return result


def verify_gateway(host):
    command = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", host, shlex.join(("python3", "-"))]
    result = subprocess.run(command, input=PILOT["GATEWAY_CHECK"].encode(), capture_output=True, timeout=20)
    require(result.returncode == 0 and json.loads(result.stdout)["gateway_logging"] is True,
            "Live notification gateway is unknown or may emit external messages")
