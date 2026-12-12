"""Core domain models for ExpiryGuard."""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from datetime import date, datetime
from enum import Enum
from typing import Any, Optional


class StoreType(str, Enum):
    PHARMACY = "pharmacy"
    KIRANA = "kirana"
    BAKERY = "bakery"


class Strategy(str, Enum):
    MONITOR = "monitor"
    EARLY_BUNDLE = "early_bundle"
    TARGETED_DISCOUNT = "targeted_discount"
    FLASH_CLEARANCE = "flash_clearance"
    DISTRIBUTOR_RETURN_ESCALATION = "distributor_return_escalation"
    SAFE_DISPOSAL_ESCALATION = "safe_disposal_escalation"
    DONATE_ESCALATION = "donate_escalation"
    EXPIRED_REMOVE_LOG = "expired_remove_log"


class EscalationReason(str, Enum):
    SAFE_DISPOSAL = "safe_disposal"
    DISTRIBUTOR_RETURN = "distributor_return"
    DONATE = "donate"
    UNLIKELY_TO_SELL = "unlikely_to_sell"
    CUSTOMER_COMPLAINT = "customer_complaint"


class FulfillmentType(str, Enum):
    PICKUP = "pickup"
    DELIVERY = "delivery"


@dataclass
class StoreRules:
    store_id: str
    name: str
    store_type: StoreType
    owner_name: str
    owner_phone: str
    max_discount_pct: int = 40
    min_margin_floor_pct: int = 5
    high_value_voice_threshold_inr: float = 1000.0
    voice_window_hours: int = 48
    allow_rx_discounts: bool = False
    allow_below_cost_clearance: bool = False
    slack_webhook_url: Optional[str] = None
    default_language: str = "en"

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "StoreRules":
        payload = dict(data)
        payload["store_type"] = StoreType(payload["store_type"])
        return cls(**payload)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["store_type"] = self.store_type.value
        return data


@dataclass
class InventoryItem:
    item_id: str
    store_id: str
    sku: str
    name: str
    category: str
    batch_no: str
    expiry_date: str  # ISO YYYY-MM-DD
    qty: int
    cost_price_inr: float
    mrp_inr: float
    daily_velocity: float
    is_medicine: bool = False
    prescription_required: bool = False
    distributor_return_days: int = 0
    owner_acknowledged: bool = False
    confirmed_by_owner: bool = True
    tags: list[str] = field(default_factory=list)

    def expiry_as_date(self) -> date:
        return date.fromisoformat(self.expiry_date)

    def days_left(self, today: date) -> int:
        return (self.expiry_as_date() - today).days

    @property
    def margin_pct(self) -> float:
        if self.mrp_inr <= 0:
            return 0.0
        return round(((self.mrp_inr - self.cost_price_inr) / self.mrp_inr) * 100.0, 2)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "InventoryItem":
        return cls(**data)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Customer:
    customer_id: str
    store_id: str
    name: str
    phone: str
    preferred_lang: str = "en"  # en, hi, te
    segments: list[str] = field(default_factory=list)
    opted_in: bool = True
    opt_out_reason: Optional[str] = None
    opt_out_at: Optional[str] = None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Customer":
        return cls(**data)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class OfferDecision:
    item_id: str
    store_id: str
    sku: str
    item_name: str
    days_left: int
    qty: int
    strategy: Strategy
    discount_pct: int
    offer_price_inr: float
    target_segments: list[str]
    at_risk_mrp_inr: float
    can_offer_to_customers: bool
    escalation_reason: Optional[EscalationReason] = None
    suggested_action: Optional[str] = None
    trigger_voice_call: bool = False
    rationale: str = ""

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["strategy"] = self.strategy.value
        data["escalation_reason"] = (
            self.escalation_reason.value if self.escalation_reason else None
        )
        return data


@dataclass
class Order:
    order_id: str
    store_id: str
    customer_id: str
    item_id: str
    qty: int
    unit_price_inr: float
    total_inr: float
    fulfillment: FulfillmentType
    language: str
    created_at: str = field(default_factory=lambda: datetime.utcnow().isoformat())

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["fulfillment"] = self.fulfillment.value
        return data


@dataclass
class Escalation:
    escalation_id: str
    store_id: str
    item_id: Optional[str]
    reason: EscalationReason
    suggested_action: str
    summary: str
    channel: str = "whatsapp+slack"
    acknowledged: bool = False
    created_at: str = field(default_factory=lambda: datetime.utcnow().isoformat())

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["reason"] = self.reason.value
        return data
