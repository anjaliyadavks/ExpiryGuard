"""Kipps CMS, WhatsApp Agent, and Voice Agent client (live API + SQLite-backed sandbox mode)."""

from __future__ import annotations

import json
import os
import threading
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from .models import Customer, Escalation, InventoryItem, Order, StoreRules
from .storage import SQLiteStorage


@dataclass
class CreditSchedule:
    whatsapp_template_cost: float = 2.0
    whatsapp_session_cost: float = 1.0
    voice_call_cost: float = 5.0
    cms_write_cost: float = 0.0


@dataclass
class DispatchLog:
    timestamp: str
    channel: str  # cms, whatsapp_template, whatsapp_session, voice, slack
    recipient: str
    payload: dict[str, Any]
    credits_used: float
    mode: str  # sandbox | live


class KippsCMSClient:
    """Thread-safe unified client for Kipps CMS storage and Kipps WhatsApp / Voice Agent APIs."""

    def __init__(
        self,
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
        whatsapp_agent_id: Optional[str] = None,
        voice_agent_id: Optional[str] = None,
        cms_collection_id: Optional[str] = None,
        mode: Optional[str] = None,
        credit_budget: float = 1000.0,
        credit_schedule: Optional[CreditSchedule] = None,
        db_path: Optional[str | Path] = None,
    ) -> None:
        self.mode = (mode or os.getenv("KIPPS_MODE", "sandbox")).strip().lower()
        if self.mode not in {"live", "sandbox"}:
            raise ValueError(f"Invalid KIPPS_MODE '{self.mode}'. Must be 'live' or 'sandbox'.")

        self.api_key = api_key or os.getenv("KIPPS_API_KEY")
        if self.mode == "live" and not self.api_key:
            raise ValueError("KIPPS_API_KEY is required when mode='live'. No silent fallback to sandbox.")

        self.base_url = (base_url or os.getenv("KIPPS_BASE_URL", "https://api.kipps.ai/v1")).rstrip("/")
        self.whatsapp_agent_id = whatsapp_agent_id or os.getenv("KIPPS_WHATSAPP_AGENT_ID", "wa-expiryguard-agent")
        self.voice_agent_id = voice_agent_id or os.getenv("KIPPS_VOICE_AGENT_ID", "voice-expiryguard-agent")
        self.cms_collection_id = cms_collection_id or os.getenv("KIPPS_CMS_COLLECTION_ID", "expiryguard-cms")
        self.live_mode = self.mode == "live"

        self.lock = threading.RLock()
        self.credit_budget = credit_budget
        self.credits_used = 0.0
        self.credit_schedule = credit_schedule or CreditSchedule()

        self.storage: Optional[SQLiteStorage] = SQLiteStorage(db_path) if db_path else None
        self.stores: dict[str, StoreRules] = {}
        self.inventory: dict[str, InventoryItem] = {}
        self.customers: dict[str, Customer] = {}
        self.orders: list[Order] = []
        self.escalations: list[Escalation] = []
        self.dispatch_logs: list[DispatchLog] = []
        self.pending_stock_batches: dict[str, list[dict[str, Any]]] = {}
        self._idempotency_keys: set[tuple[str, str]] = set()
        self._chat_messages: list[dict[str, Any]] = []

    @property
    def credits_remaining(self) -> float:
        with self.lock:
            return round(max(0.0, self.credit_budget - self.credits_used), 2)

    def load_from_dir(self, data_dir: str | Path) -> None:
        path = Path(data_dir)
        stores_raw = json.loads((path / "stores.json").read_text(encoding="utf-8"))
        inv_raw = json.loads((path / "inventory.json").read_text(encoding="utf-8"))
        cust_raw = json.loads((path / "customers.json").read_text(encoding="utf-8"))

        stores = [StoreRules.from_dict(s) for s in stores_raw]
        items = [InventoryItem.from_dict(i) for i in inv_raw]
        customers = [Customer.from_dict(c) for c in cust_raw]

        with self.lock:
            if self.storage is not None:
                if not self.storage.is_seeded():
                    self.storage.seed(stores, items, customers)
                loaded = self.storage.load_all()
                self.stores = loaded["stores"]
                self.inventory = loaded["inventory"]
                self.customers = loaded["customers"]
                self.orders = loaded["orders"]
                self.escalations = loaded["escalations"]
                self.dispatch_logs = [DispatchLog(**d) for d in loaded["dispatches"]]
                self.pending_stock_batches = loaded["pending"]
                self.credits_used = loaded["credits_used"]
            else:
                self.stores = {s.store_id: s for s in stores}
                self.inventory = {i.item_id: i for i in items}
                self.customers = {c.customer_id: c for c in customers}

    def has_idempotency_key(self, scope: str, key_str: str) -> bool:
        with self.lock:
            if self.storage is not None:
                return self.storage.has_idempotency_key(scope, key_str)
            return (scope, key_str) in self._idempotency_keys

    def mark_idempotency_key(self, scope: str, key_str: str) -> None:
        with self.lock:
            if self.storage is not None:
                self.storage.mark_idempotency_key(scope, key_str)
            self._idempotency_keys.add((scope, key_str))

    def append_chat(
        self,
        phone: str,
        direction: str,
        text: str,
        is_broadcast: bool = False,
    ) -> dict[str, Any]:
        with self.lock:
            if self.storage is not None:
                return self.storage.append_chat(phone, direction, text, is_broadcast=is_broadcast)
            entry = {
                "phone": phone,
                "direction": direction,
                "text": text,
                "is_broadcast": is_broadcast,
                "timestamp": datetime.utcnow().isoformat(),
            }
            self._chat_messages.append(entry)
            return entry

    def get_chat(self, phone: Optional[str] = None) -> list[dict[str, Any]]:
        with self.lock:
            if self.storage is not None:
                return self.storage.get_chat(phone=phone)
            if phone:
                return [m for m in self._chat_messages if m["phone"] == phone]
            return list(self._chat_messages)

    def stage_pending_batch(self, store_id: str, items: list[dict[str, Any]]) -> None:
        with self.lock:
            self.pending_stock_batches[store_id] = items
            if self.storage is not None:
                self.storage.set_pending_batch(store_id, items)

    def pop_pending_batch(self, store_id: str) -> list[dict[str, Any]]:
        with self.lock:
            if self.storage is not None:
                self.pending_stock_batches.pop(store_id, None)
                return self.storage.pop_pending_batch(store_id)
            return self.pending_stock_batches.pop(store_id, [])

    def _consume_credits(self, amount: float) -> bool:
        with self.lock:
            if self.credits_used + amount > self.credit_budget:
                return False
            self.credits_used = round(self.credits_used + amount, 2)
            if self.storage is not None:
                self.storage.set_credits_used(self.credits_used)
            return True

    def _record_dispatch(
        self,
        channel: str,
        recipient: str,
        payload: dict[str, Any],
        credits_used: float,
        mode: str,
    ) -> None:
        ts = datetime.utcnow().isoformat()
        with self.lock:
            self.dispatch_logs.append(
                DispatchLog(
                    timestamp=ts,
                    channel=channel,
                    recipient=recipient,
                    payload=payload,
                    credits_used=credits_used,
                    mode=mode,
                )
            )
            if self.storage is not None:
                self.storage.append_dispatch(ts, channel, recipient, payload, credits_used, mode)

    def _http_post(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        url = f"{self.base_url}/{path.lstrip('/')}"
        body = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=body,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.api_key}",
            },
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read().decode("utf-8")
            return json.loads(raw) if raw else {"ok": True}

    def sync_item_to_cms(self, item: InventoryItem) -> dict[str, Any]:
        """Upsert an inventory item into Kipps CMS and SQLite storage."""
        with self.lock:
            self.inventory[item.item_id] = item
            if self.storage is not None:
                self.storage.upsert_item(item)
            self._consume_credits(self.credit_schedule.cms_write_cost)
        payload = {
            "collection_id": self.cms_collection_id,
            "record_id": item.item_id,
            "data": item.to_dict(),
        }
        if self.live_mode:
            return self._http_post(f"cms/collections/{self.cms_collection_id}/records", payload)
        self._record_dispatch("cms", self.cms_collection_id, payload, self.credit_schedule.cms_write_cost, "sandbox")
        return {"ok": True, "mode": "sandbox", "item_id": item.item_id}

    def sync_customer_to_cms(self, customer: Customer) -> dict[str, Any]:
        """Upsert customer consent & language metadata into Kipps CMS and SQLite."""
        with self.lock:
            self.customers[customer.customer_id] = customer
            if self.storage is not None:
                self.storage.upsert_customer(customer)
        payload = {
            "collection_id": f"{self.cms_collection_id}-customers",
            "record_id": customer.customer_id,
            "data": customer.to_dict(),
        }
        if self.live_mode:
            return self._http_post(f"cms/collections/{self.cms_collection_id}-customers/records", payload)
        self._record_dispatch("cms", customer.customer_id, payload, 0.0, "sandbox")
        return {"ok": True, "mode": "sandbox", "customer_id": customer.customer_id}

    def send_whatsapp_template(
        self,
        to_phone: str,
        template_name: str,
        language: str,
        variables: dict[str, Any],
        customer: Optional[Customer] = None,
    ) -> dict[str, Any]:
        """Send an approved WhatsApp template via Kipps WhatsApp Agent API."""
        if customer is not None and not customer.opted_in:
            return {
                "ok": False,
                "blocked": True,
                "reason": "customer_opted_out",
                "phone": to_phone,
            }

        cost = self.credit_schedule.whatsapp_template_cost
        if not self._consume_credits(cost):
            return {"ok": False, "blocked": True, "reason": "credit_budget_exhausted"}

        payload = {
            "agent_id": self.whatsapp_agent_id,
            "to": to_phone,
            "template_name": template_name,
            "language": language,
            "variables": variables,
        }
        if self.live_mode:
            return self._http_post(f"whatsapp/agents/{self.whatsapp_agent_id}/send-template", payload)

        self._record_dispatch("whatsapp_template", to_phone, payload, cost, "sandbox")
        return {"ok": True, "mode": "sandbox", "credits_used": cost, "payload": payload}

    def send_whatsapp_session_message(
        self,
        to_phone: str,
        text: str,
        language: str = "en",
        metadata: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        """Send an interactive WhatsApp reply through Kipps WhatsApp Agent."""
        cost = self.credit_schedule.whatsapp_session_cost
        if not self._consume_credits(cost):
            return {"ok": False, "blocked": True, "reason": "credit_budget_exhausted"}

        payload = {
            "agent_id": self.whatsapp_agent_id,
            "to": to_phone,
            "language": language,
            "text": text,
            "metadata": metadata or {},
        }
        if self.live_mode:
            return self._http_post(f"whatsapp/agents/{self.whatsapp_agent_id}/send-message", payload)

        self._record_dispatch("whatsapp_session", to_phone, payload, cost, "sandbox")
        return {"ok": True, "mode": "sandbox", "credits_used": cost, "payload": payload}

    def trigger_voice_call(
        self,
        to_phone: str,
        owner_name: str,
        store_name: str,
        items_summary: list[dict[str, Any]],
        language: str = "en",
    ) -> dict[str, Any]:
        """Trigger an outbound Kipps Voice Agent call for unacknowledged <48h high-value items."""
        cost = self.credit_schedule.voice_call_cost
        if not self._consume_credits(cost):
            return {"ok": False, "blocked": True, "reason": "credit_budget_exhausted"}

        payload = {
            "agent_id": self.voice_agent_id,
            "to": to_phone,
            "language": language,
            "context": {
                "owner_name": owner_name,
                "store_name": store_name,
                "urgent_items": items_summary,
            },
        }
        if self.live_mode:
            return self._http_post(f"voice/agents/{self.voice_agent_id}/outbound-call", payload)

        self._record_dispatch("voice", to_phone, payload, cost, "sandbox")
        return {"ok": True, "mode": "sandbox", "credits_used": cost, "payload": payload}

    def notify_slack(self, webhook_url: Optional[str], text: str) -> dict[str, Any]:
        payload = {"text": text}
        if webhook_url and self.live_mode:
            body = json.dumps(payload).encode("utf-8")
            req = urllib.request.Request(
                webhook_url,
                data=body,
                method="POST",
                headers={"Content-Type": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=10) as resp:
                return {"ok": resp.status < 300}
        self._record_dispatch("slack", webhook_url or "sandbox-slack", payload, 0.0, "sandbox")
        return {"ok": True, "mode": "sandbox"}

    def find_customer_by_phone(self, phone: str) -> Optional[Customer]:
        normalized = phone.strip().replace(" ", "")
        with self.lock:
            for customer in self.customers.values():
                if customer.phone.strip().replace(" ", "") == normalized:
                    return customer
        return None

    def find_store_by_owner_phone(self, phone: str) -> Optional[StoreRules]:
        normalized = phone.strip().replace(" ", "")
        with self.lock:
            for store in self.stores.values():
                if store.owner_phone.strip().replace(" ", "") == normalized:
                    return store
        return None

    def record_order(self, order: Order) -> None:
        with self.lock:
            self.orders.append(order)
            if self.storage is not None:
                self.storage.insert_order(order)

    def record_escalation(self, escalation: Escalation) -> None:
        with self.lock:
            self.escalations.append(escalation)
            if self.storage is not None:
                self.storage.upsert_escalation(escalation)

    def acknowledge_store_escalations(self, store_id: str) -> None:
        with self.lock:
            for esc in self.escalations:
                if esc.store_id == store_id:
                    esc.acknowledged = True
                    if self.storage is not None:
                        self.storage.upsert_escalation(esc)
