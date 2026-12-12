"""Decision engine evaluating daily stock expiry, discount tiers, safety guardrails, and escalations."""

from __future__ import annotations

from datetime import date
from typing import Iterable

from .models import (
    Customer,
    EscalationReason,
    InventoryItem,
    OfferDecision,
    StoreRules,
    StoreType,
    Strategy,
)


def _clamp_discount(
    item: InventoryItem,
    rules: StoreRules,
    desired_discount_pct: int,
    allow_below_cost: bool = False,
) -> int:
    """Clamp discount against store max_discount_pct and margin floor."""
    capped = min(desired_discount_pct, rules.max_discount_pct)
    if allow_below_cost and rules.allow_below_cost_clearance:
        return max(0, capped)

    if item.mrp_inr <= 0:
        return 0
    min_allowed_price = item.cost_price_inr * (1.0 + rules.min_margin_floor_pct / 100.0)
    max_margin_discount = int(((item.mrp_inr - min_allowed_price) / item.mrp_inr) * 100.0)
    if max_margin_discount <= 0:
        return 0
    return max(0, min(capped, max_margin_discount))


def _pick_segments(item: InventoryItem, store_type: StoreType) -> list[str]:
    tags = {t.lower() for t in item.tags}
    cat = item.category.lower()
    segments: list[str] = []

    if "dairy" in cat or "dairy" in tags or "yogurt" in tags:
        segments.append("daily_dairy")
    if "snack" in cat or "snacks" in tags or "biscuit" in tags:
        segments.append("snack_lovers")
    if store_type == StoreType.BAKERY or "bakery" in cat or "cake" in tags or "bread" in tags:
        segments.append("evening_bakery")
    if "wellness" in cat or "otc" in tags or "vitamin" in tags:
        segments.append("wellness_regulars")
    if "staples" in cat or "family" in tags:
        segments.append("family_shoppers")

    if not segments:
        segments.append("all_opted_in")
    return segments


def evaluate_item(item: InventoryItem, rules: StoreRules, today: date) -> OfferDecision:
    """Evaluate a single inventory batch and decide action, discount, segment, and escalations."""
    days_left = item.days_left(today)
    at_risk_mrp = round(item.qty * item.mrp_inr, 2)

    if item.qty <= 0:
        return OfferDecision(
            item_id=item.item_id,
            store_id=item.store_id,
            sku=item.sku,
            item_name=item.name,
            days_left=days_left,
            qty=item.qty,
            strategy=Strategy.MONITOR,
            discount_pct=0,
            offer_price_inr=item.mrp_inr,
            target_segments=[],
            at_risk_mrp_inr=0.0,
            can_offer_to_customers=False,
            rationale="Zero stock remaining.",
        )

    if not item.confirmed_by_owner:
        return OfferDecision(
            item_id=item.item_id,
            store_id=item.store_id,
            sku=item.sku,
            item_name=item.name,
            days_left=days_left,
            qty=item.qty,
            strategy=Strategy.MONITOR,
            discount_pct=0,
            offer_price_inr=item.mrp_inr,
            target_segments=[],
            at_risk_mrp_inr=at_risk_mrp,
            can_offer_to_customers=False,
            rationale="Awaiting owner confirmation of extracted invoice/stock details.",
        )

    # Hard safety guardrail: expired products are NEVER offered for sale.
    if days_left <= 0:
        if item.is_medicine:
            return OfferDecision(
                item_id=item.item_id,
                store_id=item.store_id,
                sku=item.sku,
                item_name=item.name,
                days_left=days_left,
                qty=item.qty,
                strategy=Strategy.SAFE_DISPOSAL_ESCALATION,
                discount_pct=0,
                offer_price_inr=0.0,
                target_segments=[],
                at_risk_mrp_inr=at_risk_mrp,
                can_offer_to_customers=False,
                escalation_reason=EscalationReason.SAFE_DISPOSAL,
                suggested_action="Remove immediately from shelf; quarantine and schedule safe pharmaceutical disposal.",
                rationale="Expired medicine blocked from customer sale.",
            )
        return OfferDecision(
            item_id=item.item_id,
            store_id=item.store_id,
            sku=item.sku,
            item_name=item.name,
            days_left=days_left,
            qty=item.qty,
            strategy=Strategy.EXPIRED_REMOVE_LOG,
            discount_pct=0,
            offer_price_inr=0.0,
            target_segments=[],
            at_risk_mrp_inr=at_risk_mrp,
            can_offer_to_customers=False,
            escalation_reason=EscalationReason.SAFE_DISPOSAL,
            suggested_action="Remove expired stock from shelf and log spoilage.",
            rationale="Expired perishable/packaged product blocked from sale.",
        )

    # Pharmacy-specific guardrails
    if item.is_medicine:
        if item.distributor_return_days > 0 and days_left <= item.distributor_return_days:
            return OfferDecision(
                item_id=item.item_id,
                store_id=item.store_id,
                sku=item.sku,
                item_name=item.name,
                days_left=days_left,
                qty=item.qty,
                strategy=Strategy.DISTRIBUTOR_RETURN_ESCALATION,
                discount_pct=0,
                offer_price_inr=item.mrp_inr,
                target_segments=[],
                at_risk_mrp_inr=at_risk_mrp,
                can_offer_to_customers=False,
                escalation_reason=EscalationReason.DISTRIBUTOR_RETURN,
                suggested_action=f"Initiate distributor credit-note return within {days_left} days before expiry.",
                trigger_voice_call=(
                    days_left * 24 <= rules.voice_window_hours
                    and at_risk_mrp >= rules.high_value_voice_threshold_inr
                    and not item.owner_acknowledged
                ),
                rationale="Medicine eligible for distributor return window.",
            )

        if item.prescription_required and not rules.allow_rx_discounts:
            days_to_clear = item.qty / max(item.daily_velocity, 0.1)
            needs_escalation = days_left <= 14 and days_to_clear > days_left
            return OfferDecision(
                item_id=item.item_id,
                store_id=item.store_id,
                sku=item.sku,
                item_name=item.name,
                days_left=days_left,
                qty=item.qty,
                strategy=(
                    Strategy.DISTRIBUTOR_RETURN_ESCALATION
                    if needs_escalation
                    else Strategy.MONITOR
                ),
                discount_pct=0,
                offer_price_inr=item.mrp_inr,
                target_segments=[],
                at_risk_mrp_inr=at_risk_mrp,
                can_offer_to_customers=False,
                escalation_reason=EscalationReason.UNLIKELY_TO_SELL if needs_escalation else None,
                suggested_action=(
                    "Prescription medicine cannot be promoted via WhatsApp offers; check distributor return or pharmacist review."
                    if needs_escalation
                    else None
                ),
                trigger_voice_call=(
                    needs_escalation
                    and days_left * 24 <= rules.voice_window_hours
                    and at_risk_mrp >= rules.high_value_voice_threshold_inr
                    and not item.owner_acknowledged
                ),
                rationale="Rx medicine promotional offers disabled by safety policy.",
            )

    days_to_clear = item.qty / max(item.daily_velocity, 0.1)
    voice_eligible = (
        days_left * 24 <= rules.voice_window_hours
        and at_risk_mrp >= rules.high_value_voice_threshold_inr
        and not item.owner_acknowledged
    )

    # Bakery uses ultra-short shelf-life thresholds
    if rules.store_type == StoreType.BAKERY:
        if days_left > 4 and days_to_clear <= days_left * 0.8:
            return OfferDecision(
                item_id=item.item_id,
                store_id=item.store_id,
                sku=item.sku,
                item_name=item.name,
                days_left=days_left,
                qty=item.qty,
                strategy=Strategy.MONITOR,
                discount_pct=0,
                offer_price_inr=item.mrp_inr,
                target_segments=[],
                at_risk_mrp_inr=at_risk_mrp,
                can_offer_to_customers=False,
                rationale="Bakery stock moving normally.",
            )
        if days_left <= 1:
            discount = _clamp_discount(item, rules, 40, allow_below_cost=True)
            unlikely = item.qty > max(item.daily_velocity * 2.5, 4)
            return OfferDecision(
                item_id=item.item_id,
                store_id=item.store_id,
                sku=item.sku,
                item_name=item.name,
                days_left=days_left,
                qty=item.qty,
                strategy=Strategy.FLASH_CLEARANCE,
                discount_pct=discount,
                offer_price_inr=round(item.mrp_inr * (1.0 - discount / 100.0), 2),
                target_segments=_pick_segments(item, rules.store_type),
                at_risk_mrp_inr=at_risk_mrp,
                can_offer_to_customers=True,
                escalation_reason=EscalationReason.DONATE if unlikely else None,
                suggested_action=(
                    "Run same-day evening flash offer; donate unsold trays before closing."
                    if unlikely
                    else None
                ),
                trigger_voice_call=voice_eligible,
                rationale=f"Bakery 24h clearance: {days_to_clear:.1f}d stock vs {days_left}d left.",
            )
        if days_left <= 2:
            discount = _clamp_discount(item, rules, 25)
            return OfferDecision(
                item_id=item.item_id,
                store_id=item.store_id,
                sku=item.sku,
                item_name=item.name,
                days_left=days_left,
                qty=item.qty,
                strategy=Strategy.TARGETED_DISCOUNT,
                discount_pct=discount,
                offer_price_inr=round(item.mrp_inr * (1.0 - discount / 100.0), 2),
                target_segments=_pick_segments(item, rules.store_type),
                at_risk_mrp_inr=at_risk_mrp,
                can_offer_to_customers=True,
                trigger_voice_call=voice_eligible,
                rationale=f"Bakery 48h targeted discount: {days_to_clear:.1f}d stock vs {days_left}d left.",
            )
        discount = _clamp_discount(item, rules, 15)
        return OfferDecision(
            item_id=item.item_id,
            store_id=item.store_id,
            sku=item.sku,
            item_name=item.name,
            days_left=days_left,
            qty=item.qty,
            strategy=Strategy.EARLY_BUNDLE,
            discount_pct=discount,
            offer_price_inr=round(item.mrp_inr * (1.0 - discount / 100.0), 2),
            target_segments=_pick_segments(item, rules.store_type),
            at_risk_mrp_inr=at_risk_mrp,
            can_offer_to_customers=True,
            rationale="Bakery early combo offer.",
        )

    # Kirana & OTC Pharmacy thresholds
    if days_left > 21 or (days_left > 7 and days_to_clear <= days_left * 0.75):
        return OfferDecision(
            item_id=item.item_id,
            store_id=item.store_id,
            sku=item.sku,
            item_name=item.name,
            days_left=days_left,
            qty=item.qty,
            strategy=Strategy.MONITOR,
            discount_pct=0,
            offer_price_inr=item.mrp_inr,
            target_segments=[],
            at_risk_mrp_inr=at_risk_mrp,
            can_offer_to_customers=False,
            rationale=f"Healthy velocity ({days_to_clear:.1f}d stock vs {days_left}d left).",
        )

    if days_left <= 3:
        discount = _clamp_discount(item, rules, 35, allow_below_cost=True)
        unlikely = days_to_clear > days_left * 2.5
        return OfferDecision(
            item_id=item.item_id,
            store_id=item.store_id,
            sku=item.sku,
            item_name=item.name,
            days_left=days_left,
            qty=item.qty,
            strategy=Strategy.FLASH_CLEARANCE,
            discount_pct=discount,
            offer_price_inr=round(item.mrp_inr * (1.0 - discount / 100.0), 2),
            target_segments=_pick_segments(item, rules.store_type),
            at_risk_mrp_inr=at_risk_mrp,
            can_offer_to_customers=True,
            escalation_reason=EscalationReason.DONATE if unlikely else None,
            suggested_action=(
                "High remaining volume vs <3 days left; push flash offer and prepare community donation if unsold."
                if unlikely
                else None
            ),
            trigger_voice_call=voice_eligible,
            rationale=f"Critical window ({days_left}d left, {days_to_clear:.1f}d stock).",
        )

    if days_left <= 10:
        discount = _clamp_discount(item, rules, 20)
        return OfferDecision(
            item_id=item.item_id,
            store_id=item.store_id,
            sku=item.sku,
            item_name=item.name,
            days_left=days_left,
            qty=item.qty,
            strategy=Strategy.TARGETED_DISCOUNT,
            discount_pct=discount,
            offer_price_inr=round(item.mrp_inr * (1.0 - discount / 100.0), 2),
            target_segments=_pick_segments(item, rules.store_type),
            at_risk_mrp_inr=at_risk_mrp,
            can_offer_to_customers=True,
            trigger_voice_call=voice_eligible,
            rationale=f"Mid-window targeted discount ({days_left}d left, {days_to_clear:.1f}d stock).",
        )

    discount = _clamp_discount(item, rules, 10)
    return OfferDecision(
        item_id=item.item_id,
        store_id=item.store_id,
        sku=item.sku,
        item_name=item.name,
        days_left=days_left,
        qty=item.qty,
        strategy=Strategy.EARLY_BUNDLE,
        discount_pct=discount,
        offer_price_inr=round(item.mrp_inr * (1.0 - discount / 100.0), 2),
        target_segments=_pick_segments(item, rules.store_type),
        at_risk_mrp_inr=at_risk_mrp,
        can_offer_to_customers=True,
        rationale=f"Early preventive bundle ({days_left}d left, {days_to_clear:.1f}d stock).",
    )


def select_eligible_customers(
    customers: Iterable[Customer],
    store_id: str,
    target_segments: list[str],
) -> list[Customer]:
    """Return ONLY opted-in customers for the store matching the target segment."""
    eligible: list[Customer] = []
    segment_set = set(target_segments)
    for customer in customers:
        if customer.store_id != store_id:
            continue
        if not customer.opted_in:
            continue
        if "all_opted_in" in segment_set or segment_set.intersection(customer.segments):
            eligible.append(customer)
    return eligible
