"""Lightweight HTTP REST server exposing direct API & webhook endpoints for Kipps and n8n."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Optional
from urllib.parse import parse_qs, urlparse

from .agent_router import ExpiryGuardService, parse_csv_stock_batch
from .cms_client import KippsCMSClient
from .models import FulfillmentType


def create_service(
    data_dir: str | Path = "data",
    credit_budget: float = 1000.0,
    db_path: Optional[str | Path] = "data/expiryguard.db",
) -> ExpiryGuardService:
    path = Path(data_dir)
    if not path.exists():
        raise FileNotFoundError(f"Data directory not found: {path}")
    cms = KippsCMSClient(credit_budget=credit_budget, db_path=db_path)
    cms.load_from_dir(path)
    return ExpiryGuardService(cms)


class ExpiryGuardHTTPHandler(BaseHTTPRequestHandler):
    service: ExpiryGuardService
    webhook_secret: Optional[str] = None

    def _send_json(self, status_code: int, payload: dict[str, Any]) -> None:
        raw = json.dumps(payload, indent=2, ensure_ascii=False).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _read_raw_and_json(self) -> tuple[bytes, dict[str, Any]]:
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0:
            return b"", {}
        raw_bytes = self.rfile.read(length)
        raw_text = raw_bytes.decode("utf-8")
        return raw_bytes, (json.loads(raw_text) if raw_text else {})

    def _is_authorized(self, raw_bytes: bytes) -> bool:
        secret = self.webhook_secret
        if not secret:
            return True
        provided_secret = self.headers.get("X-Webhook-Secret", "")
        auth_header = self.headers.get("Authorization", "")
        if provided_secret and hmac.compare_digest(provided_secret, secret):
            return True
        if auth_header.startswith("Bearer ") and hmac.compare_digest(auth_header[7:], secret):
            return True
        sig = self.headers.get("X-ExpiryGuard-Signature", "")
        if sig:
            expected = hmac.new(secret.encode("utf-8"), raw_bytes, hashlib.sha256).hexdigest()
            return hmac.compare_digest(sig.lower(), expected.lower())
        return False

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A003
        # Keep server output clean unless explicitly inspected.
        return

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        query = parse_qs(parsed.query)

        ui_routes = {
            "/",
            "/ui",
            "/dashboard",
            "/3d-twin",
            "/whatsapp",
            "/n8n",
            "/voice",
            "/inventory",
            "/escalations",
            "/contacts",
            "/endpoints",
        }
        if parsed.path in ui_routes:
            html_path = Path(__file__).resolve().parent / "dashboard.html"
            raw = html_path.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return

        if parsed.path in ("/health", "/api/v1/health"):
            self._send_json(
                200,
                {
                    "status": "ok",
                    "mode": "live" if self.service.cms.live_mode else "sandbox",
                    "stores": len(self.service.cms.stores),
                    "inventory_items": len(self.service.cms.inventory),
                    "credits_remaining": self.service.cms.credits_remaining,
                },
            )
            return

        if parsed.path == "/api/v1/endpoints":
            self._send_json(
                200,
                {
                    "ui_routes": [
                        {"path": "/dashboard", "description": "Full ExpiryGuard 3D & WhatsApp Command Center"},
                        {"path": "/3d-twin", "description": "Focused 3D Store Inventory Twin"},
                        {"path": "/whatsapp", "description": "Focused Kipps WhatsApp Agent Simulator"},
                        {"path": "/n8n", "description": "n8n Pipeline & Raw Kipps Telemetry"},
                        {"path": "/voice", "description": "Kipps Voice Agent <48h Alert Console"},
                        {"path": "/inventory", "description": "Kipps CMS Inventory & Policy Table"},
                        {"path": "/escalations", "description": "Human Escalations & Orders"},
                        {"path": "/contacts", "description": "Customer Contacts & Consent Matrix"},
                        {"path": "/endpoints", "description": "Interactive API Endpoint Explorer"},
                    ],
                    "api_routes": [
                        {"method": "GET", "path": "/api/v1/health", "description": "Service health, mode & credits"},
                        {"method": "GET", "path": "/api/v1/endpoints", "description": "List all UI and API endpoints"},
                        {"method": "GET", "path": "/api/v1/cms/inventory", "description": "Fetch Kipps CMS inventory"},
                        {"method": "GET", "path": "/api/v1/kipps/logs", "description": "Fetch dispatches, orders, escalations, chat & contacts"},
                        {"method": "GET", "path": "/api/v1/kipps/chat", "description": "Fetch persisted WhatsApp chat history"},
                        {"method": "GET", "path": "/api/v1/simulation/roi", "description": "Live Before vs After sell-through & INR saved"},
                        {"method": "GET", "path": "/api/v1/reports/weekly", "description": "Weekly savings & recovery report"},
                        {"method": "POST", "path": "/api/v1/daily-check", "description": "Run daily expiry engine + Kipps offers + voice triggers"},
                        {"method": "POST", "path": "/api/v1/cms/stage-invoice", "description": "Stage extracted owner invoice batch for confirmation"},
                        {"method": "POST", "path": "/api/v1/cms/upload-csv", "description": "Parse and stage owner CSV stock upload for confirmation"},
                        {"method": "POST", "path": "/api/v1/kipps/webhook/whatsapp", "description": "Inbound WhatsApp webhook (EN/HI/TE/STOP/ACK/CONFIRM)"},
                        {"method": "POST", "path": "/api/v1/kipps/functions/place-order", "description": "Kipps API Function: reserve stock & place order"},
                        {"method": "POST", "path": "/api/v1/kipps/functions/confirm-stock", "description": "Kipps API Function: confirm & save stock batch"},
                    ],
                },
            )
            return

        if parsed.path == "/api/v1/reports/weekly":
            store_id = query.get("store_id", [None])[0]
            today_str = query.get("date", [None])[0]
            run_date = date.fromisoformat(today_str) if today_str else None
            self._send_json(200, self.service.build_weekly_report(store_id=store_id, today=run_date))
            return

        if parsed.path == "/api/v1/cms/inventory":
            store_id = query.get("store_id", [None])[0]
            items = [
                i.to_dict()
                for i in self.service.cms.inventory.values()
                if store_id is None or i.store_id == store_id
            ]
            self._send_json(200, {"items": items, "count": len(items)})
            return

        if parsed.path == "/api/v1/kipps/chat":
            phone = query.get("phone", [None])[0]
            self._send_json(200, {"messages": self.service.cms.get_chat(phone=phone)})
            return

        if parsed.path == "/api/v1/simulation/roi":
            store_id = query.get("store_id", [None])[0]
            today_str = query.get("date", [None])[0]
            run_date = date.fromisoformat(today_str) if today_str else None
            self._send_json(200, self.service.compute_live_roi(store_id=store_id, today=run_date))
            return

        if parsed.path == "/api/v1/kipps/logs":
            self._send_json(
                200,
                {
                    "customers": [c.to_dict() for c in self.service.cms.customers.values()],
                    "stores": [s.to_dict() for s in self.service.cms.stores.values()],
                    "orders": [o.to_dict() for o in self.service.cms.orders],
                    "escalations": [e.to_dict() for e in self.service.cms.escalations],
                    "chat_messages": self.service.cms.get_chat(),
                    "dispatch_logs": [
                        {
                            "timestamp": d.timestamp,
                            "channel": d.channel,
                            "recipient": d.recipient,
                            "payload": d.payload,
                            "credits_used": d.credits_used,
                            "mode": d.mode,
                        }
                        for d in self.service.cms.dispatch_logs
                    ],
                    "credits_used": self.service.cms.credits_used,
                    "credits_remaining": self.service.cms.credits_remaining,
                },
            )
            return

        self._send_json(404, {"error": "not_found", "path": parsed.path})

    def do_POST(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        try:
            raw_bytes, body = self._read_raw_and_json()
        except json.JSONDecodeError as exc:
            self._send_json(400, {"error": "invalid_json", "detail": str(exc)})
            return

        if not self._is_authorized(raw_bytes):
            self._send_json(401, {"error": "unauthorized", "detail": "Invalid or missing webhook signature/secret."})
            return

        if parsed.path == "/api/v1/daily-check":
            today_str = body.get("date")
            run_date = date.fromisoformat(today_str) if today_str else None
            store_id = body.get("store_id")
            result = self.service.run_daily_check(today=run_date, store_id=store_id)
            self._send_json(200, result)
            return

        if parsed.path == "/api/v1/kipps/webhook/whatsapp":
            from_phone = str(body.get("from", "")).strip()
            text = str(body.get("text", "")).strip()
            today_str = body.get("date")
            run_date = date.fromisoformat(today_str) if today_str else None
            if not from_phone or not text:
                self._send_json(400, {"error": "from and text are required"})
                return
            result = self.service.handle_whatsapp_message(from_phone=from_phone, text=text, today=run_date)
            self._send_json(200, result)
            return

        if parsed.path == "/api/v1/kipps/functions/place-order":
            phone = str(body.get("phone", "")).strip()
            item_id = str(body.get("item_id", "")).strip()
            qty = int(body.get("qty", 1))
            fulfillment = FulfillmentType(body.get("fulfillment", "pickup"))
            today_str = body.get("date")
            run_date = date.fromisoformat(today_str) if today_str else None
            customer = self.service.cms.find_customer_by_phone(phone)
            if not customer:
                self._send_json(404, {"error": "customer_not_found"})
                return
            result = self.service.place_order(
                customer=customer,
                item_id=item_id,
                qty=qty,
                fulfillment=fulfillment,
                language=body.get("language"),
                today=run_date,
            )
            self._send_json(200 if result.get("ok") else 400, result)
            return

        if parsed.path == "/api/v1/kipps/functions/confirm-stock":
            store_id = str(body.get("store_id", "")).strip()
            items = body.get("items", [])
            if not store_id or not isinstance(items, list):
                self._send_json(400, {"error": "store_id and items[] required"})
                return
            result = self.service.confirm_owner_stock_batch(store_id=store_id, items_payload=items)
            self._send_json(200, result)
            return

        if parsed.path == "/api/v1/cms/stage-invoice":
            store_id = str(body.get("store_id", "")).strip()
            items = body.get("items", [])
            if not store_id or not isinstance(items, list) or not items:
                self._send_json(400, {"error": "store_id and non-empty items[] required"})
                return
            self.service.cms.stage_pending_batch(store_id, items)
            rules = self.service.cms.stores.get(store_id)
            summary = ", ".join(f"{i.get('name')} (qty {i.get('qty')}, exp {i.get('expiry_date')})" for i in items)
            if rules:
                msg = f"Extracted invoice batch: {summary}. Reply CONFIRM to save into Kipps CMS."
                self.service.cms.send_whatsapp_session_message(
                    rules.owner_phone,
                    msg,
                    language=rules.default_language,
                )
                self.service.cms.append_chat(rules.owner_phone, "in", msg, is_broadcast=True)
            self._send_json(200, {"ok": True, "store_id": store_id, "staged_count": len(items), "summary": summary})
            return

        if parsed.path == "/api/v1/cms/upload-csv":
            store_id = str(body.get("store_id", "")).strip()
            csv_text = str(body.get("csv", "")).strip()
            if not store_id or not csv_text:
                self._send_json(400, {"error": "store_id and csv are required"})
                return
            try:
                items = parse_csv_stock_batch(csv_text, store_id)
            except ValueError as exc:
                self._send_json(400, {"error": "invalid_csv", "detail": str(exc)})
                return
            self.service.cms.stage_pending_batch(store_id, items)
            rules = self.service.cms.stores.get(store_id)
            summary = ", ".join(f"{i['name']} (qty {i['qty']}, exp {i['expiry_date']})" for i in items)
            if rules:
                msg = f"CSV Stock Extracted ({len(items)} items): {summary}. Reply CONFIRM to save into Kipps CMS."
                self.service.cms.send_whatsapp_session_message(rules.owner_phone, msg, language=rules.default_language)
                self.service.cms.append_chat(rules.owner_phone, "in", msg, is_broadcast=True)
            self._send_json(200, {"ok": True, "store_id": store_id, "staged_count": len(items), "items": items, "summary": summary})
            return

        self._send_json(404, {"error": "not_found", "path": parsed.path})


def make_server(
    host: str = "127.0.0.1",
    port: int = 8080,
    service: Optional[ExpiryGuardService] = None,
    webhook_secret: Optional[str] = None,
) -> ThreadingHTTPServer:
    svc = service or create_service()
    secret = webhook_secret if webhook_secret is not None else os.getenv("EXPIRYGUARD_WEBHOOK_SECRET")

    class BoundHandler(ExpiryGuardHTTPHandler):
        service = svc
        webhook_secret = secret

    return ThreadingHTTPServer((host, port), BoundHandler)


if __name__ == "__main__":
    server = make_server()
    print("ExpiryGuard API server listening on http://127.0.0.1:8080")
    server.serve_forever()
