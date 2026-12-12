"""Multilingual (EN/HI/TE) Kipps WhatsApp Agent router, order processor, and daily workflow."""

from __future__ import annotations

import csv
import io
import re
import uuid
from datetime import date, datetime
from typing import Any, Optional

from .cms_client import KippsCMSClient
from .decision_engine import evaluate_item, select_eligible_customers
from .models import (
    Customer,
    Escalation,
    EscalationReason,
    FulfillmentType,
    InventoryItem,
    OfferDecision,
    Order,
    StoreRules,
)

OPT_OUT_KEYWORDS = {
    "stop",
    "unsubscribe",
    "optout",
    "opt-out",
    "opt out",
    "cancel offers",
    "roko",
    "band karo",
    "रोकें",
    "रोको",
    "बंद करो",
    "aapandi",
    "vaddu",
    "ఆపండి",
    "వద్దు",
}

COMPLAINT_KEYWORDS = {
    "expired",
    "spoiled",
    "damaged",
    "refund",
    "complaint",
    "bad quality",
    "खराब",
    "शिकायत",
    "ఎక్స్పైర్",
    "పాడైపోయింది",
    "ఫిర్యాదు",
}

CONFIRM_KEYWORDS = {"yes", "confirm", "confirmed", "ok", "haan", "हाँ", "అవును"}
ACK_KEYWORDS = {"ack", "acknowledged", "noted", "done", "ठीक है", "సరే"}

LOCALIZED_ALIASES: dict[str, str] = {
    "दही": "dahi",
    "పెరుగు": "dahi",
    "पनीर": "paneer",
    "పనీర్": "paneer",
    "केक": "cake",
    "కేక్": "cake",
    "पफ": "puff",
    "పఫ్": "puff",
    "चिप्स": "chips",
    "చిప్స్": "chips",
    "दूध": "milk",
    "పాలు": "milk",
    "विटामिन": "vitamin",
    "విటమిన్": "vitamin",
}


def normalize_for_item_matching(text: str) -> str:
    normalized = text.lower()
    for local_word, ascii_alias in LOCALIZED_ALIASES.items():
        if local_word in normalized:
            normalized = f"{normalized} {ascii_alias}"
    return normalized


def parse_csv_stock_batch(csv_text: str, store_id: str) -> list[dict[str, Any]]:
    """Parse owner-uploaded CSV stock lines into staging item dictionaries."""
    reader = csv.DictReader(io.StringIO(csv_text.strip()))
    items: list[dict[str, Any]] = []
    for idx, row in enumerate(reader, start=1):
        name = (row.get("name") or "").strip()
        expiry = (row.get("expiry_date") or "").strip()
        if not name or not expiry:
            raise ValueError(f"CSV row {idx} missing required 'name' or 'expiry_date'.")
        items.append(
            {
                "item_id": (row.get("item_id") or f"csv-{uuid.uuid4().hex[:6]}").strip(),
                "store_id": store_id,
                "sku": (row.get("sku") or f"SKU-{idx:03d}").strip(),
                "name": name,
                "category": (row.get("category") or "general").strip(),
                "batch_no": (row.get("batch_no") or f"B{idx:02d}").strip(),
                "expiry_date": expiry,
                "qty": int(row.get("qty") or 1),
                "cost_price_inr": float(row.get("cost_price_inr") or 0.0),
                "mrp_inr": float(row.get("mrp_inr") or 0.0),
                "daily_velocity": float(row.get("daily_velocity") or 1.0),
                "is_medicine": str(row.get("is_medicine", "false")).strip().lower() in {"1", "true", "yes"},
                "prescription_required": str(row.get("prescription_required", "false")).strip().lower()
                in {"1", "true", "yes"},
                "distributor_return_days": int(row.get("distributor_return_days") or 0),
                "tags": [t.strip() for t in (row.get("tags") or "").split("|") if t.strip()],
            }
        )
    if not items:
        raise ValueError("CSV must contain at least one data row.")
    return items

MESSAGES = {
    "en": {
        "opt_out": "You have been unsubscribed immediately. You will not receive further ExpiryGuard offers. Reply START anytime to rejoin.",
        "order_confirmed": "Order confirmed! {qty}x {item_name} at ₹{total:.2f} ({fulfillment}). Store: {store_name}.",
        "out_of_stock": "Sorry, {item_name} only has {available} unit(s) left or is no longer available.",
        "complaint_ack": "We are sorry about this issue. Your concern has been escalated immediately to {owner_name} ({store_name}) for resolution.",
        "no_active_offer": "No active offer matched your message. Reply with item name and quantity (e.g., '2 pickup' or '1 delivery'), or reply STOP to opt out.",
    },
    "hi": {
        "opt_out": "आपको तुरंत अनसब्सक्राइब कर दिया गया है। अब आपको कोई ऑफर मैसेज नहीं मिलेगा।",
        "order_confirmed": "ऑर्डर कन्फर्म! {qty}x {item_name} कुल ₹{total:.2f} ({fulfillment})। स्टोर: {store_name}।",
        "out_of_stock": "माफ़ करें, {item_name} की केवल {available} यूनिट बची है या उपलब्ध नहीं है।",
        "complaint_ack": "असुविधा के लिए खेद है। आपकी शिकायत तुरंत {owner_name} ({store_name}) को भेज दी गई है।",
        "no_active_offer": "कोई सक्रिय ऑफर नहीं मिला। कृपया मात्रा और 'pickup' या 'delivery' लिखें, या बंद करने के लिए STOP भेजें।",
    },
    "te": {
        "opt_out": "మీరు వెంటనే అన్‌సబ్‌స్క్రైబ్ చేయబడ్డారు. ఇకపై ఎక్స్‌పైరీగార్డ్ ఆఫర్లు రావు.",
        "order_confirmed": "ఆర్డర్ కన్ఫర్మ్ అయింది! {qty}x {item_name} మొత్తం ₹{total:.2f} ({fulfillment}). స్టోర్: {store_name}.",
        "out_of_stock": "క్షమించండి, {item_name} లో {available} యూనిట్లు మాత్రమే అందుబాటులో ఉన్నాయి.",
        "complaint_ack": "అసౌకర్యానికి క్షమించండి. మీ ఫిర్యాదును వెంటనే {owner_name} ({store_name}) కు పంపాము.",
        "no_active_offer": "యాక్టివ్ ఆఫర్ కనబడలేదు. దయచేసి సంఖ్య మరియు 'pickup' లేదా 'delivery' అని పంపండి, లేదా ఆపడానికి STOP పంపండి.",
    },
}


def detect_language(text: str, fallback: str = "en") -> str:
    if re.search(r"[\u0900-\u097F]", text):
        return "hi"
    if re.search(r"[\u0C00-\u0C7F]", text):
        return "te"
    lowered = text.lower()
    if any(w in lowered for w in ("haan", "chahiye", "roko", "de do", "pickup chahiye")):
        return "hi"
    if any(w in lowered for w in ("kavali", "aapandi", "vaddu", "avunu")):
        return "te"
    return fallback if fallback in MESSAGES else "en"


def parse_order_intent(text: str) -> tuple[int, FulfillmentType]:
    lowered = text.lower()
    qty_match = re.search(r"\b(\d+)\b", lowered)
    qty = int(qty_match.group(1)) if qty_match else 1
    qty = max(1, min(qty, 50))

    delivery_tokens = ("delivery", "deliver", "home", "डिलीवरी", "घर", "డెలివరీ", "ఇంటికి")
    fulfillment = (
        FulfillmentType.DELIVERY
        if any(tok in lowered for tok in delivery_tokens)
        else FulfillmentType.PICKUP
    )
    return qty, fulfillment


class ExpiryGuardService:
    """Coordinates Kipps CMS, Decision Engine, WhatsApp Agent, Voice Agent, and Escalations."""

    def __init__(self, cms: KippsCMSClient) -> None:
        self.cms = cms
        self.active_offers_by_phone: dict[str, list[OfferDecision]] = {}
        self.active_decisions: dict[str, OfferDecision] = {}

    def run_daily_check(
        self,
        today: Optional[date] = None,
        store_id: Optional[str] = None,
        max_offers_per_customer: int = 2,
    ) -> dict[str, Any]:
        run_date = today or date.today()
        decisions: list[OfferDecision] = []
        offers_sent: list[dict[str, Any]] = []
        escalations_created: list[dict[str, Any]] = []
        voice_calls: list[dict[str, Any]] = []
        customer_daily_counts: dict[str, int] = {}
        voice_items_by_store: dict[str, list[OfferDecision]] = {}

        for item in list(self.cms.inventory.values()):
            if store_id and item.store_id != store_id:
                continue
            rules = self.cms.stores.get(item.store_id)
            if not rules:
                continue

            decision = evaluate_item(item, rules, run_date)
            decisions.append(decision)
            self.active_decisions[item.item_id] = decision

            if decision.can_offer_to_customers:
                eligible = select_eligible_customers(
                    self.cms.customers.values(),
                    item.store_id,
                    decision.target_segments,
                )
                for customer in eligible:
                    if customer_daily_counts.get(customer.customer_id, 0) >= max_offers_per_customer:
                        continue
                    existing = self.active_offers_by_phone.setdefault(customer.phone, [])
                    if all(d.item_id != item.item_id for d in existing):
                        existing.append(decision)
                    offer_key = f"{run_date.isoformat()}:{item.item_id}:{customer.customer_id}"
                    if self.cms.has_idempotency_key("offer", offer_key):
                        customer_daily_counts[customer.customer_id] = (
                            customer_daily_counts.get(customer.customer_id, 0) + 1
                        )
                        continue
                    res = self.cms.send_whatsapp_template(
                        to_phone=customer.phone,
                        template_name=f"expiryguard_offer_{decision.strategy.value}",
                        language=customer.preferred_lang,
                        variables={
                            "customer_name": customer.name,
                            "store_name": rules.name,
                            "item_name": item.name,
                            "discount_pct": decision.discount_pct,
                            "offer_price": decision.offer_price_inr,
                            "mrp": item.mrp_inr,
                            "days_left": decision.days_left,
                        },
                        customer=customer,
                    )
                    if res.get("ok"):
                        self.cms.mark_idempotency_key("offer", offer_key)
                        customer_daily_counts[customer.customer_id] = (
                            customer_daily_counts.get(customer.customer_id, 0) + 1
                        )
                        offer_text = (
                            f"[{rules.name}] {item.name}: {decision.discount_pct}% OFF -> ₹{decision.offer_price_inr} "
                            f"({decision.days_left}d left)"
                        )
                        self.cms.append_chat(customer.phone, "in", offer_text, is_broadcast=True)
                        offers_sent.append(
                            {
                                "customer_id": customer.customer_id,
                                "phone": customer.phone,
                                "lang": customer.preferred_lang,
                                "item_id": item.item_id,
                                "discount_pct": decision.discount_pct,
                                "offer_price_inr": decision.offer_price_inr,
                            }
                        )

            if decision.escalation_reason is not None:
                esc_key = f"{run_date.isoformat()}:{item.item_id}:{decision.escalation_reason.value}"
                if not self.cms.has_idempotency_key("escalation", esc_key):
                    self.cms.mark_idempotency_key("escalation", esc_key)
                    esc = self._create_escalation(
                        rules=rules,
                        item_id=item.item_id,
                        reason=decision.escalation_reason,
                        suggested_action=decision.suggested_action or decision.rationale,
                        summary=(
                            f"[{rules.name}] {item.name} (Batch {item.batch_no}, Qty {item.qty}, "
                            f"MRP ₹{item.mrp_inr}, Days left: {decision.days_left}) -> {decision.suggested_action}"
                        ),
                    )
                    escalations_created.append(esc.to_dict())

            if decision.trigger_voice_call:
                voice_items_by_store.setdefault(rules.store_id, []).append(decision)

        for sid, urgent_decisions in voice_items_by_store.items():
            voice_key = f"{run_date.isoformat()}:{sid}"
            if self.cms.has_idempotency_key("voice", voice_key):
                continue
            self.cms.mark_idempotency_key("voice", voice_key)
            rules = self.cms.stores[sid]
            summary_items = [
                {
                    "item_id": d.item_id,
                    "item_name": d.item_name,
                    "qty": d.qty,
                    "days_left": d.days_left,
                    "at_risk_mrp_inr": d.at_risk_mrp_inr,
                    "suggested_action": d.suggested_action or d.strategy.value,
                }
                for d in urgent_decisions
            ]
            call_res = self.cms.trigger_voice_call(
                to_phone=rules.owner_phone,
                owner_name=rules.owner_name,
                store_name=rules.name,
                items_summary=summary_items,
                language=rules.default_language,
            )
            voice_calls.append({"store_id": sid, "items": summary_items, "result": call_res})

        return {
            "date": run_date.isoformat(),
            "evaluated_count": len(decisions),
            "decisions": [d.to_dict() for d in decisions],
            "offers_sent_count": len(offers_sent),
            "offers_sent": offers_sent,
            "escalations_count": len(escalations_created),
            "escalations": escalations_created,
            "voice_calls_count": len(voice_calls),
            "voice_calls": voice_calls,
            "credits_used": self.cms.credits_used,
            "credits_remaining": self.cms.credits_remaining,
        }

    def _create_escalation(
        self,
        rules: StoreRules,
        item_id: Optional[str],
        reason: EscalationReason,
        suggested_action: str,
        summary: str,
    ) -> Escalation:
        esc = Escalation(
            escalation_id=f"esc-{uuid.uuid4().hex[:8]}",
            store_id=rules.store_id,
            item_id=item_id,
            reason=reason,
            suggested_action=suggested_action,
            summary=summary,
        )
        self.cms.record_escalation(esc)
        self.cms.send_whatsapp_session_message(
            to_phone=rules.owner_phone,
            text=f"ExpiryGuard Alert ({reason.value}): {summary}\nReply ACK to acknowledge.",
            language=rules.default_language,
            metadata={"escalation_id": esc.escalation_id},
        )
        self.cms.notify_slack(rules.slack_webhook_url, summary)
        return esc

    def place_order(
        self,
        customer: Customer,
        item_id: str,
        qty: int,
        fulfillment: FulfillmentType,
        language: Optional[str] = None,
        today: Optional[date] = None,
    ) -> dict[str, Any]:
        run_date = today or date.today()
        lang = language or customer.preferred_lang
        with self.cms.lock:
            item = self.cms.inventory.get(item_id)
            rules = self.cms.stores.get(customer.store_id)
            if not item or not rules:
                return {"ok": False, "error": "item_or_store_not_found"}

            # Enforce hard expiry and pharmacy guardrails at order time as well.
            if item.days_left(run_date) <= 0:
                return {"ok": False, "blocked": True, "error": "item_expired"}
            if item.is_medicine and item.prescription_required and not rules.allow_rx_discounts:
                return {"ok": False, "blocked": True, "error": "rx_medicine_offer_blocked"}
            if item.qty < qty or qty <= 0:
                return {
                    "ok": False,
                    "error": "insufficient_stock",
                    "available": item.qty,
                    "message": MESSAGES[lang]["out_of_stock"].format(
                        item_name=item.name, available=item.qty
                    ),
                }

            decision = self.active_decisions.get(item_id) or evaluate_item(item, rules, run_date)
            unit_price = decision.offer_price_inr if decision.can_offer_to_customers else item.mrp_inr
            total = round(unit_price * qty, 2)

            item.qty -= qty
            self.cms.sync_item_to_cms(item)

            order = Order(
                order_id=f"ord-{uuid.uuid4().hex[:8]}",
                store_id=rules.store_id,
                customer_id=customer.customer_id,
                item_id=item.item_id,
                qty=qty,
                unit_price_inr=unit_price,
                total_inr=total,
                fulfillment=fulfillment,
                language=lang,
            )
            self.cms.record_order(order)

        reply = MESSAGES[lang]["order_confirmed"].format(
            qty=qty,
            item_name=item.name,
            total=total,
            fulfillment=fulfillment.value,
            store_name=rules.name,
        )
        self.cms.send_whatsapp_session_message(customer.phone, reply, language=lang)
        self.cms.append_chat(customer.phone, "in", reply)
        return {"ok": True, "order": order.to_dict(), "remaining_qty": item.qty, "reply": reply}

    def confirm_owner_stock_batch(self, store_id: str, items_payload: list[dict[str, Any]]) -> dict[str, Any]:
        """Confirm extracted invoice/list stock details and write them to Kipps CMS."""
        synced: list[str] = []
        for raw in items_payload:
            payload = dict(raw)
            payload["store_id"] = store_id
            payload["confirmed_by_owner"] = True
            item = InventoryItem.from_dict(payload)
            self.cms.sync_item_to_cms(item)
            synced.append(item.item_id)
        return {"ok": True, "store_id": store_id, "confirmed_items": synced}

    def handle_whatsapp_message(
        self,
        from_phone: str,
        text: str,
        today: Optional[date] = None,
    ) -> dict[str, Any]:
        """Handle incoming WhatsApp message from either a Store Owner or a Customer."""
        run_date = today or date.today()
        self.cms.append_chat(from_phone, "out", text)
        owner_store = self.cms.find_store_by_owner_phone(from_phone)
        if owner_store:
            return self._handle_owner_message(owner_store, text, run_date)

        customer = self.cms.find_customer_by_phone(from_phone)
        if not customer:
            return {"ok": False, "error": "unknown_sender", "phone": from_phone}

        lang = detect_language(text, fallback=customer.preferred_lang)
        lowered = normalize_for_item_matching(text.strip())

        # 1. Instant STOP / opt-out compliance
        if any(kw in lowered for kw in OPT_OUT_KEYWORDS):
            customer.opted_in = False
            customer.opt_out_reason = text.strip()
            customer.opt_out_at = datetime.utcnow().isoformat()
            self.cms.sync_customer_to_cms(customer)
            reply = MESSAGES[lang]["opt_out"]
            self.cms.send_whatsapp_session_message(customer.phone, reply, language=lang)
            self.cms.append_chat(customer.phone, "in", reply)
            return {"ok": True, "action": "opted_out", "customer_id": customer.customer_id, "reply": reply}

        # 2. Customer complaint -> instant human escalation
        if any(kw in lowered for kw in COMPLAINT_KEYWORDS):
            rules = self.cms.stores[customer.store_id]
            esc = self._create_escalation(
                rules=rules,
                item_id=None,
                reason=EscalationReason.CUSTOMER_COMPLAINT,
                suggested_action="Call or message customer within 30 mins to resolve quality/expiry complaint.",
                summary=f"[{rules.name}] Customer {customer.name} ({customer.phone}) reported: '{text}'",
            )
            reply = MESSAGES[lang]["complaint_ack"].format(
                owner_name=rules.owner_name, store_name=rules.name
            )
            self.cms.send_whatsapp_session_message(customer.phone, reply, language=lang)
            self.cms.append_chat(customer.phone, "in", reply)
            return {"ok": True, "action": "escalated_complaint", "escalation_id": esc.escalation_id, "reply": reply}

        # 3. Order understanding in EN / HI / TE
        offers = self.active_offers_by_phone.get(customer.phone, [])
        matched_decision: Optional[OfferDecision] = None
        generic_tokens = {"pack", "box", "pcs", "fresh", "classic", "400g", "500g", "200g"}
        for dec in reversed(offers):
            item_tokens = [
                tok
                for tok in re.findall(r"[a-z0-9]+", dec.item_name.lower())
                if len(tok) >= 3 and tok not in generic_tokens
            ]
            if (
                dec.item_name.lower() in lowered
                or dec.sku.lower() in lowered
                or any(tok in lowered for tok in item_tokens)
            ):
                matched_decision = dec
                break
        if not matched_decision and len(offers) == 1:
            matched_decision = offers[0]
        elif not matched_decision and len(offers) > 1:
            item_names = ", ".join(d.item_name for d in offers)
            reply = f"Please specify which item you want ({item_names}) along with quantity and pickup/delivery."
            self.cms.send_whatsapp_session_message(customer.phone, reply, language=lang)
            self.cms.append_chat(customer.phone, "in", reply)
            return {"ok": False, "action": "clarify_item", "reply": reply}

        if not matched_decision:
            reply = MESSAGES[lang]["no_active_offer"]
            self.cms.send_whatsapp_session_message(customer.phone, reply, language=lang)
            self.cms.append_chat(customer.phone, "in", reply)
            return {"ok": False, "action": "no_active_offer", "reply": reply}

        qty, fulfillment = parse_order_intent(text)
        res = self.place_order(
            customer=customer,
            item_id=matched_decision.item_id,
            qty=qty,
            fulfillment=fulfillment,
            language=lang,
            today=run_date,
        )
        if not res.get("ok") and res.get("message"):
            self.cms.send_whatsapp_session_message(customer.phone, res["message"], language=lang)
            self.cms.append_chat(customer.phone, "in", res["message"])
        return res

    def _handle_owner_message(self, rules: StoreRules, text: str, run_date: date) -> dict[str, Any]:
        lowered = text.strip().lower()

        if any(kw in lowered for kw in ACK_KEYWORDS):
            acked_items: list[str] = []
            for item in self.cms.inventory.values():
                if item.store_id == rules.store_id and item.days_left(run_date) <= 2:
                    item.owner_acknowledged = True
                    self.cms.sync_item_to_cms(item)
                    acked_items.append(item.item_id)
            self.cms.acknowledge_store_escalations(rules.store_id)
            reply = f"Acknowledged for {rules.name}. Marked {len(acked_items)} urgent item(s) as reviewed; voice call suppressed."
            self.cms.send_whatsapp_session_message(rules.owner_phone, reply, language=rules.default_language)
            self.cms.append_chat(rules.owner_phone, "in", reply)
            return {"ok": True, "action": "owner_acknowledged", "items": acked_items, "reply": reply}

        if any(kw in lowered for kw in CONFIRM_KEYWORDS):
            pending = self.cms.pop_pending_batch(rules.store_id)
            if pending:
                res = self.confirm_owner_stock_batch(rules.store_id, pending)
                reply = f"Confirmed and saved {len(res['confirmed_items'])} item(s) into Kipps CMS for {rules.name}."
            else:
                confirmed_ids = []
                for item in self.cms.inventory.values():
                    if item.store_id == rules.store_id and not item.confirmed_by_owner:
                        item.confirmed_by_owner = True
                        self.cms.sync_item_to_cms(item)
                        confirmed_ids.append(item.item_id)
                reply = f"Confirmed {len(confirmed_ids)} pending item(s) for {rules.name}."
            self.cms.send_whatsapp_session_message(rules.owner_phone, reply, language=rules.default_language)
            self.cms.append_chat(rules.owner_phone, "in", reply)
            return {"ok": True, "action": "stock_confirmed", "reply": reply}

        if "report" in lowered:
            report = self.build_weekly_report(store_id=rules.store_id, today=run_date)
            reply = (
                f"Weekly Report ({rules.name}): {report['orders_count']} orders saved "
                f"₹{report['revenue_recovered_inr']:.2f}; {report['escalations_count']} escalation(s)."
            )
            self.cms.send_whatsapp_session_message(rules.owner_phone, reply, language=rules.default_language)
            self.cms.append_chat(rules.owner_phone, "in", reply)
            return {"ok": True, "action": "weekly_report", "report": report, "reply": reply}

        reply = (
            f"Hi {rules.owner_name} ({rules.name}): reply CONFIRM for stock uploads, "
            "ACK for urgent alerts, or REPORT for your weekly savings summary."
        )
        self.cms.send_whatsapp_session_message(rules.owner_phone, reply, language=rules.default_language)
        self.cms.append_chat(rules.owner_phone, "in", reply)
        return {"ok": True, "action": "owner_help", "reply": reply}

    def compute_live_roi(
        self,
        store_id: Optional[str] = None,
        today: Optional[date] = None,
    ) -> dict[str, Any]:
        """Compute Before vs After sell-through rate and INR saved from live CMS state."""
        run_date = today or date.today()
        promo_by_item: dict[str, int] = {}
        promo_rev_by_item: dict[str, float] = {}
        for o in self.cms.orders:
            if store_id and o.store_id != store_id:
                continue
            promo_by_item[o.item_id] = promo_by_item.get(o.item_id, 0) + o.qty
            promo_rev_by_item[o.item_id] = promo_rev_by_item.get(o.item_id, 0.0) + o.total_inr

        eligible_units = 0
        baseline_units = 0.0
        baseline_rev = 0.0
        after_units = 0.0
        after_rev = 0.0
        distributor_return_rev = 0.0

        for item in self.cms.inventory.values():
            if store_id and item.store_id != store_id:
                continue
            d = item.days_left(run_date)
            if d <= 0:
                continue
            sold_promo = promo_by_item.get(item.item_id, 0)
            orig_qty = item.qty + sold_promo
            if item.is_medicine and item.prescription_required:
                if item.distributor_return_days > 0 and d <= item.distributor_return_days:
                    distributor_return_rev += round(item.qty * item.cost_price_inr * 0.85, 2)
                continue

            eligible_units += orig_qty
            nat_base = min(float(orig_qty), item.daily_velocity * d)
            baseline_units += nat_base
            baseline_rev += nat_base * item.mrp_inr

            nat_after = min(float(item.qty), item.daily_velocity * d)
            after_units += min(float(orig_qty), sold_promo + nat_after)
            after_rev += promo_rev_by_item.get(item.item_id, 0.0) + nat_after * item.mrp_inr

        after_total_rev = round(after_rev + distributor_return_rev, 2)
        base_pct = round((baseline_units / max(eligible_units, 1)) * 100.0, 1)
        after_pct = round((after_units / max(eligible_units, 1)) * 100.0, 1)
        return {
            "eligible_units": eligible_units,
            "baseline_sell_through_pct": base_pct,
            "after_sell_through_pct": after_pct,
            "baseline_revenue_inr": round(baseline_rev, 2),
            "after_total_value_inr": after_total_rev,
            "distributor_return_inr": round(distributor_return_rev, 2),
            "net_inr_saved": round(after_total_rev - baseline_rev, 2),
        }

    def build_weekly_report(
        self,
        store_id: Optional[str] = None,
        today: Optional[date] = None,
    ) -> dict[str, Any]:
        run_date = today or date.today()
        orders = [
            o for o in self.cms.orders if (store_id is None or o.store_id == store_id)
        ]
        escalations = [
            e for e in self.cms.escalations if (store_id is None or e.store_id == store_id)
        ]
        near_expiry = [
            i
            for i in self.cms.inventory.values()
            if (store_id is None or i.store_id == store_id) and 0 < i.days_left(run_date) <= 14 and i.qty > 0
        ]
        revenue_recovered = round(sum(o.total_inr for o in orders), 2)
        units_saved = sum(o.qty for o in orders)
        return {
            "date": run_date.isoformat(),
            "store_id": store_id or "all",
            "orders_count": len(orders),
            "units_saved": units_saved,
            "revenue_recovered_inr": revenue_recovered,
            "near_expiry_active_skus": len(near_expiry),
            "escalations_count": len(escalations),
            "credits_used": self.cms.credits_used,
            "credits_remaining": self.cms.credits_remaining,
        }
