"""SQLite persistence layer with thread-safe locking and idempotency tracking."""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from .models import (
    Customer,
    Escalation,
    EscalationReason,
    FulfillmentType,
    InventoryItem,
    Order,
    StoreRules,
)


class SQLiteStorage:
    """Thread-safe SQLite backing store for Kipps CMS state, chat history, and idempotency."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self.lock:
            cur = self.conn.cursor()
            cur.executescript(
                """
                CREATE TABLE IF NOT EXISTS meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS stores (
                    store_id TEXT PRIMARY KEY,
                    json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS inventory (
                    item_id TEXT PRIMARY KEY,
                    store_id TEXT NOT NULL,
                    json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS customers (
                    customer_id TEXT PRIMARY KEY,
                    store_id TEXT NOT NULL,
                    phone TEXT NOT NULL,
                    json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS orders (
                    order_id TEXT PRIMARY KEY,
                    store_id TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS escalations (
                    escalation_id TEXT PRIMARY KEY,
                    store_id TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS dispatch_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    channel TEXT NOT NULL,
                    recipient TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    credits_used REAL NOT NULL,
                    mode TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS chat_messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    phone TEXT NOT NULL,
                    direction TEXT NOT NULL,
                    text TEXT NOT NULL,
                    is_broadcast INTEGER NOT NULL DEFAULT 0,
                    timestamp TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS idempotency_keys (
                    scope TEXT NOT NULL,
                    key_str TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (scope, key_str)
                );
                CREATE TABLE IF NOT EXISTS pending_batches (
                    store_id TEXT PRIMARY KEY,
                    json TEXT NOT NULL
                );
                """
            )
            self.conn.commit()

    def is_seeded(self) -> bool:
        with self.lock:
            row = self.conn.execute("SELECT COUNT(*) AS c FROM stores").fetchone()
            return bool(row and row["c"] > 0)

    def seed(
        self,
        stores: list[StoreRules],
        inventory: list[InventoryItem],
        customers: list[Customer],
    ) -> None:
        with self.lock:
            cur = self.conn.cursor()
            for s in stores:
                cur.execute(
                    "INSERT OR REPLACE INTO stores (store_id, json) VALUES (?, ?)",
                    (s.store_id, json.dumps(s.to_dict())),
                )
            for item in inventory:
                cur.execute(
                    "INSERT OR REPLACE INTO inventory (item_id, store_id, json) VALUES (?, ?, ?)",
                    (item.item_id, item.store_id, json.dumps(item.to_dict())),
                )
            for c in customers:
                cur.execute(
                    "INSERT OR REPLACE INTO customers (customer_id, store_id, phone, json) VALUES (?, ?, ?, ?)",
                    (c.customer_id, c.store_id, c.phone, json.dumps(c.to_dict())),
                )
            cur.execute("INSERT OR IGNORE INTO meta (key, value) VALUES ('credits_used', '0.0')")
            self.conn.commit()

    def load_all(self) -> dict[str, Any]:
        with self.lock:
            stores = {
                r["store_id"]: StoreRules.from_dict(json.loads(r["json"]))
                for r in self.conn.execute("SELECT store_id, json FROM stores")
            }
            inventory = {
                r["item_id"]: InventoryItem.from_dict(json.loads(r["json"]))
                for r in self.conn.execute("SELECT item_id, json FROM inventory")
            }
            customers = {
                r["customer_id"]: Customer.from_dict(json.loads(r["json"]))
                for r in self.conn.execute("SELECT customer_id, json FROM customers")
            }
            orders = []
            for r in self.conn.execute("SELECT json FROM orders ORDER BY created_at"):
                d = json.loads(r["json"])
                d["fulfillment"] = FulfillmentType(d["fulfillment"])
                orders.append(Order(**d))
            escalations = []
            for r in self.conn.execute("SELECT json FROM escalations ORDER BY created_at"):
                d = json.loads(r["json"])
                d["reason"] = EscalationReason(d["reason"])
                escalations.append(Escalation(**d))
            dispatches = [
                {
                    "timestamp": r["timestamp"],
                    "channel": r["channel"],
                    "recipient": r["recipient"],
                    "payload": json.loads(r["payload_json"]),
                    "credits_used": r["credits_used"],
                    "mode": r["mode"],
                }
                for r in self.conn.execute("SELECT * FROM dispatch_logs ORDER BY id")
            ]
            pending = {
                r["store_id"]: json.loads(r["json"])
                for r in self.conn.execute("SELECT store_id, json FROM pending_batches")
            }
            row = self.conn.execute("SELECT value FROM meta WHERE key='credits_used'").fetchone()
            credits_used = float(row["value"]) if row else 0.0
            return {
                "stores": stores,
                "inventory": inventory,
                "customers": customers,
                "orders": orders,
                "escalations": escalations,
                "dispatches": dispatches,
                "pending": pending,
                "credits_used": credits_used,
            }

    def upsert_item(self, item: InventoryItem) -> None:
        with self.lock:
            self.conn.execute(
                "INSERT OR REPLACE INTO inventory (item_id, store_id, json) VALUES (?, ?, ?)",
                (item.item_id, item.store_id, json.dumps(item.to_dict())),
            )
            self.conn.commit()

    def upsert_customer(self, customer: Customer) -> None:
        with self.lock:
            self.conn.execute(
                "INSERT OR REPLACE INTO customers (customer_id, store_id, phone, json) VALUES (?, ?, ?, ?)",
                (customer.customer_id, customer.store_id, customer.phone, json.dumps(customer.to_dict())),
            )
            self.conn.commit()

    def insert_order(self, order: Order) -> None:
        with self.lock:
            self.conn.execute(
                "INSERT OR REPLACE INTO orders (order_id, store_id, created_at, json) VALUES (?, ?, ?, ?)",
                (order.order_id, order.store_id, order.created_at, json.dumps(order.to_dict())),
            )
            self.conn.commit()

    def upsert_escalation(self, esc: Escalation) -> None:
        with self.lock:
            self.conn.execute(
                "INSERT OR REPLACE INTO escalations (escalation_id, store_id, created_at, json) VALUES (?, ?, ?, ?)",
                (esc.escalation_id, esc.store_id, esc.created_at, json.dumps(esc.to_dict())),
            )
            self.conn.commit()

    def append_dispatch(
        self,
        timestamp: str,
        channel: str,
        recipient: str,
        payload: dict[str, Any],
        credits_used: float,
        mode: str,
    ) -> None:
        with self.lock:
            self.conn.execute(
                """
                INSERT INTO dispatch_logs (timestamp, channel, recipient, payload_json, credits_used, mode)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (timestamp, channel, recipient, json.dumps(payload), credits_used, mode),
            )
            self.conn.commit()

    def set_credits_used(self, credits_used: float) -> None:
        with self.lock:
            self.conn.execute(
                "INSERT OR REPLACE INTO meta (key, value) VALUES ('credits_used', ?)",
                (str(credits_used),),
            )
            self.conn.commit()

    def set_pending_batch(self, store_id: str, items: list[dict[str, Any]]) -> None:
        with self.lock:
            self.conn.execute(
                "INSERT OR REPLACE INTO pending_batches (store_id, json) VALUES (?, ?)",
                (store_id, json.dumps(items)),
            )
            self.conn.commit()

    def pop_pending_batch(self, store_id: str) -> list[dict[str, Any]]:
        with self.lock:
            row = self.conn.execute(
                "SELECT json FROM pending_batches WHERE store_id = ?", (store_id,)
            ).fetchone()
            self.conn.execute("DELETE FROM pending_batches WHERE store_id = ?", (store_id,))
            self.conn.commit()
            return json.loads(row["json"]) if row else []

    def has_idempotency_key(self, scope: str, key_str: str) -> bool:
        with self.lock:
            row = self.conn.execute(
                "SELECT 1 FROM idempotency_keys WHERE scope = ? AND key_str = ?",
                (scope, key_str),
            ).fetchone()
            return row is not None

    def mark_idempotency_key(self, scope: str, key_str: str) -> None:
        with self.lock:
            self.conn.execute(
                "INSERT OR IGNORE INTO idempotency_keys (scope, key_str, created_at) VALUES (?, ?, ?)",
                (scope, key_str, datetime.utcnow().isoformat()),
            )
            self.conn.commit()

    def append_chat(
        self,
        phone: str,
        direction: str,
        text: str,
        is_broadcast: bool = False,
        timestamp: Optional[str] = None,
    ) -> dict[str, Any]:
        ts = timestamp or datetime.utcnow().isoformat()
        with self.lock:
            self.conn.execute(
                """
                INSERT INTO chat_messages (phone, direction, text, is_broadcast, timestamp)
                VALUES (?, ?, ?, ?, ?)
                """,
                (phone, direction, text, 1 if is_broadcast else 0, ts),
            )
            self.conn.commit()
        return {
            "phone": phone,
            "direction": direction,
            "text": text,
            "is_broadcast": is_broadcast,
            "timestamp": ts,
        }

    def get_chat(self, phone: Optional[str] = None) -> list[dict[str, Any]]:
        with self.lock:
            if phone:
                rows = self.conn.execute(
                    "SELECT phone, direction, text, is_broadcast, timestamp FROM chat_messages WHERE phone = ? ORDER BY id",
                    (phone,),
                ).fetchall()
            else:
                rows = self.conn.execute(
                    "SELECT phone, direction, text, is_broadcast, timestamp FROM chat_messages ORDER BY id"
                ).fetchall()
            return [
                {
                    "phone": r["phone"],
                    "direction": r["direction"],
                    "text": r["text"],
                    "is_broadcast": bool(r["is_broadcast"]),
                    "timestamp": r["timestamp"],
                }
                for r in rows
            ]

    def close(self) -> None:
        with self.lock:
            self.conn.close()
