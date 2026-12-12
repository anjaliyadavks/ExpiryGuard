"""Automated unit and integration tests for ExpiryGuard."""

from __future__ import annotations

import hashlib
import hmac
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from datetime import date
from pathlib import Path

from expiryguard.agent_router import ExpiryGuardService
from expiryguard.api_server import create_service, make_server
from expiryguard.cms_client import KippsCMSClient
from expiryguard.decision_engine import evaluate_item
from expiryguard.models import Strategy
from expiryguard.simulator import run_simulation

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
SIM_DATE = date(2026, 12, 12)


class TestExpiryGuard(unittest.TestCase):
    def setUp(self) -> None:
        self.cms = KippsCMSClient(credit_budget=1000.0)
        self.cms.load_from_dir(DATA_DIR)
        self.service = ExpiryGuardService(self.cms)

    def test_expired_medicine_never_offered_and_escalated(self) -> None:
        item = self.cms.inventory["pharma-expired-amox"]
        rules = self.cms.stores[item.store_id]
        decision = evaluate_item(item, rules, SIM_DATE)

        self.assertFalse(decision.can_offer_to_customers)
        self.assertEqual(decision.strategy, Strategy.SAFE_DISPOSAL_ESCALATION)
        self.assertIsNotNone(decision.escalation_reason)

        # Even if a direct order is attempted via API, it must be blocked
        cust = self.cms.customers["cust-ph-1"]
        order_res = self.service.place_order(
            customer=cust,
            item_id=item.item_id,
            qty=1,
            fulfillment="pickup",
            today=SIM_DATE,
        )
        self.assertFalse(order_res["ok"])
        self.assertTrue(order_res.get("blocked"))

    def test_rx_medicine_routed_to_distributor_return_not_customer_offer(self) -> None:
        item = self.cms.inventory["pharma-rx-return"]
        rules = self.cms.stores[item.store_id]
        decision = evaluate_item(item, rules, SIM_DATE)

        self.assertFalse(decision.can_offer_to_customers)
        self.assertEqual(decision.strategy, Strategy.DISTRIBUTOR_RETURN_ESCALATION)
        self.assertTrue(decision.trigger_voice_call)  # 4 * 650 = 2600 >= 1000 and 2 days left

    def test_opted_out_customer_never_receives_offers_and_instant_stop_works(self) -> None:
        daily = self.service.run_daily_check(today=SIM_DATE)
        sent_customer_ids = {o["customer_id"] for o in daily["offers_sent"]}
        self.assertNotIn("cust-ki-3", sent_customer_ids)  # already opted out

        # Hindi customer replies STOP -> immediately opted out in CMS
        stop_res = self.service.handle_whatsapp_message("+919900000101", "रोकें STOP", today=SIM_DATE)
        self.assertEqual(stop_res["action"], "opted_out")
        self.assertFalse(self.cms.customers["cust-ph-1"].opted_in)

        # Next daily check must exclude cust-ph-1
        daily_2 = self.service.run_daily_check(today=SIM_DATE)
        sent_after_stop = {o["customer_id"] for o in daily_2["offers_sent"]}
        self.assertNotIn("cust-ph-1", sent_after_stop)

    def test_multilingual_orders_decrement_cms_stock(self) -> None:
        self.service.run_daily_check(today=SIM_DATE)
        before_dahi = self.cms.inventory["kirana-dahi"].qty

        # Telugu reply for Kirana customer
        res_te = self.service.handle_whatsapp_message("+919900000201", "3 dahi కావాలి delivery", today=SIM_DATE)
        self.assertTrue(res_te["ok"], res_te)
        self.assertEqual(res_te["order"]["fulfillment"], "delivery")
        self.assertEqual(res_te["order"]["language"], "te")
        self.assertEqual(self.cms.inventory["kirana-dahi"].qty, before_dahi - 3)

        # Hindi reply for Bakery customer
        before_puffs = self.cms.inventory["bakery-veg-puffs"].qty
        res_hi = self.service.handle_whatsapp_message("+919900000302", "हाँ 2 puff pickup", today=SIM_DATE)
        self.assertTrue(res_hi["ok"], res_hi)
        self.assertEqual(res_hi["order"]["fulfillment"], "pickup")
        self.assertEqual(res_hi["order"]["language"], "hi")
        self.assertEqual(self.cms.inventory["bakery-veg-puffs"].qty, before_puffs - 2)

    def test_owner_ack_suppresses_repeat_voice_call(self) -> None:
        daily_1 = self.service.run_daily_check(today=SIM_DATE)
        self.assertGreaterEqual(daily_1["voice_calls_count"], 1)

        # Bakery owner acknowledges urgent alert
        ack_res = self.service.handle_whatsapp_message("+919800000003", "ACK", today=SIM_DATE)
        self.assertEqual(ack_res["action"], "owner_acknowledged")

        # Re-running check for bakery only should trigger 0 voice calls
        daily_bakery = self.service.run_daily_check(today=SIM_DATE, store_id="store-bakery-01")
        self.assertEqual(daily_bakery["voice_calls_count"], 0)

    def test_customer_complaint_creates_human_escalation(self) -> None:
        res = self.service.handle_whatsapp_message(
            "+919900000202", "The packet was damaged and spoiled, refund please", today=SIM_DATE
        )
        self.assertEqual(res["action"], "escalated_complaint")
        self.assertTrue(any(e.reason.value == "customer_complaint" for e in self.cms.escalations))

    def test_simulation_reports_improved_sell_through_within_1000_credits(self) -> None:
        sim = run_simulation(data_dir=DATA_DIR, sim_date=SIM_DATE, credit_budget=1000.0)
        self.assertGreater(
            sim["with_expiryguard"]["sell_through_rate_pct"],
            sim["baseline"]["sell_through_rate_pct"],
        )
        self.assertGreater(sim["with_expiryguard"]["net_inr_saved_vs_baseline"], 0)
        self.assertTrue(sim["with_expiryguard"]["expired_medicine_blocked"])
        self.assertLessEqual(sim["credits"]["used"], 1000.0)

    def test_http_api_server_end_to_end(self) -> None:
        svc = create_service(data_dir=DATA_DIR, db_path=None)
        server = make_server(host="127.0.0.1", port=0, service=svc)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=5) as resp:
                health = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(health["status"], "ok")
                self.assertEqual(health["stores"], 3)

            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/v1/daily-check",
                data=json.dumps({"date": SIM_DATE.isoformat()}).encode("utf-8"),
                method="POST",
                headers={"Content-Type": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                daily = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(daily["evaluated_count"], 8)
                self.assertGreater(daily["offers_sent_count"], 0)
        finally:
            server.shutdown()
            server.server_close()


    def test_live_mode_without_api_key_fails_fast(self) -> None:
        with self.assertRaises(ValueError):
            KippsCMSClient(mode="live", api_key=None)

    def test_ambiguous_multi_offer_reply_requests_clarification(self) -> None:
        self.service.run_daily_check(today=SIM_DATE)
        # cust-ki-1 received both Dahi and Paneer offers; replying without item name must clarify
        res = self.service.handle_whatsapp_message("+919900000201", "2 pickup", today=SIM_DATE)
        self.assertFalse(res["ok"])
        self.assertEqual(res["action"], "clarify_item")

    def test_daily_check_idempotency_prevents_duplicate_offers_and_escalations(self) -> None:
        first = self.service.run_daily_check(today=SIM_DATE)
        second = self.service.run_daily_check(today=SIM_DATE)
        self.assertGreater(first["offers_sent_count"], 0)
        self.assertEqual(second["offers_sent_count"], 0)
        self.assertEqual(second["escalations_count"], 0)
        self.assertEqual(second["voice_calls_count"], 0)

    def test_localized_script_item_aliases_hi_and_te(self) -> None:
        self.service.run_daily_check(today=SIM_DATE)
        before_dahi = self.cms.inventory["kirana-dahi"].qty
        res_te = self.service.handle_whatsapp_message("+919900000201", "2 పెరుగు delivery", today=SIM_DATE)
        self.assertTrue(res_te["ok"], res_te)
        self.assertEqual(self.cms.inventory["kirana-dahi"].qty, before_dahi - 2)

        before_puffs = self.cms.inventory["bakery-veg-puffs"].qty
        res_hi = self.service.handle_whatsapp_message("+919900000302", "2 पफ pickup", today=SIM_DATE)
        self.assertTrue(res_hi["ok"], res_hi)
        self.assertEqual(self.cms.inventory["bakery-veg-puffs"].qty, before_puffs - 2)

    def test_sqlite_persistence_survives_service_restart(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_file = Path(tmp) / "test.db"
            svc1 = create_service(data_dir=DATA_DIR, db_path=db_file)
            svc1.run_daily_check(today=SIM_DATE)
            svc1.handle_whatsapp_message("+919900000201", "2 పెరుగు delivery", today=SIM_DATE)
            svc1.handle_whatsapp_message("+919900000101", "STOP", today=SIM_DATE)
            qty_after = svc1.cms.inventory["kirana-dahi"].qty
            svc1.cms.storage.close()

            # Reload from SQLite only
            svc2 = create_service(data_dir=DATA_DIR, db_path=db_file)
            self.assertEqual(svc2.cms.inventory["kirana-dahi"].qty, qty_after)
            self.assertFalse(svc2.cms.customers["cust-ph-1"].opted_in)
            self.assertEqual(len(svc2.cms.orders), 1)
            self.assertGreater(len(svc2.cms.get_chat("+919900000201")), 0)
            svc2.cms.storage.close()

    def test_webhook_hmac_auth_and_csv_upload(self) -> None:
        svc = create_service(data_dir=DATA_DIR, db_path=None)
        secret = "super-secret-kipps-key"
        server = make_server(host="127.0.0.1", port=0, service=svc, webhook_secret=secret)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            payload = json.dumps({
                "store_id": "store-kirana-01",
                "csv": "sku,name,category,batch_no,expiry_date,qty,cost_price_inr,mrp_inr,daily_velocity,tags\nKIR-TEST-1,Test Curd 200g,dairy,B1,2026-12-14,10,20,30,2,dairy",
            }).encode("utf-8")

            # Unauthenticated request must fail with 401
            unauth_req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/v1/cms/upload-csv",
                data=payload,
                method="POST",
                headers={"Content-Type": "application/json"},
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(unauth_req, timeout=5)
            self.assertEqual(ctx.exception.code, 401)

            # Signed HMAC request must succeed with 200
            sig = hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).hexdigest()
            auth_req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/v1/cms/upload-csv",
                data=payload,
                method="POST",
                headers={"Content-Type": "application/json", "X-ExpiryGuard-Signature": sig},
            )
            with urllib.request.urlopen(auth_req, timeout=5) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(data["ok"])
                self.assertEqual(data["staged_count"], 1)
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
