"""Simulation runner comparing baseline vs ExpiryGuard across Pharmacy, Kirana, and Bakery."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any

from .agent_router import ExpiryGuardService
from .cms_client import KippsCMSClient


def run_simulation(
    data_dir: str | Path = "data",
    sim_date: date = date(2026, 12, 12),
    credit_budget: float = 1000.0,
) -> dict[str, Any]:
    """Run a realistic multi-store simulation and report sell-through & INR saved."""
    cms = KippsCMSClient(credit_budget=credit_budget)
    cms.load_from_dir(data_dir)
    service = ExpiryGuardService(cms)

    # 1. Calculate Baseline (without ExpiryGuard) on eligible non-expired near-expiry stock
    baseline_sellable_units = 0
    baseline_expected_sold = 0.0
    baseline_expected_revenue = 0.0
    total_at_risk_mrp = 0.0

    initial_qty_map: dict[str, int] = {}
    for item in cms.inventory.values():
        initial_qty_map[item.item_id] = item.qty
        days_left = item.days_left(sim_date)
        if days_left <= 0:
            continue
        if item.is_medicine and item.prescription_required:
            # Rx items cannot be promoted via customer discounts; tracked separately for distributor returns.
            continue
        baseline_sellable_units += item.qty
        total_at_risk_mrp += item.qty * item.mrp_inr
        natural_sold = min(float(item.qty), item.daily_velocity * days_left)
        baseline_expected_sold += natural_sold
        baseline_expected_revenue += natural_sold * item.mrp_inr

    baseline_sell_through_pct = round(
        (baseline_expected_sold / max(baseline_sellable_units, 1)) * 100.0, 1
    )

    # 2. Run ExpiryGuard Daily Check (Kipps CMS + Decision Engine + WhatsApp + Voice)
    daily_res = service.run_daily_check(today=sim_date)

    # 3. Simulate multilingual customer responses & owner ACK
    simulated_replies = [
        ("+919900000101", "हाँ 4 vitamin दे दो pickup"),    # Hindi customer buys Vitamin D3
        ("+919900000102", "3 vitamin delivery"),            # English customer buys Vitamin D3
        ("+919900000201", "4 పెరుగు కావాలి pickup"),         # Telugu script customer buys Dahi
        ("+919900000202", "5 chips delivery"),              # Telugu customer buys snacks
        ("+919900000301", "2 cake pickup"),                 # English customer buys truffle cake
        ("+919900000302", "3 पफ डिलीवरी"),                  # Hindi script customer buys puffs
        ("+919800000001", "ACK"),                           # Pharmacy owner acknowledges Rx return alert
        ("+919800000003", "ACK"),                           # Bakery owner acknowledges 48h cake alert
    ]

    reply_outcomes = []
    for phone, msg in simulated_replies:
        reply_outcomes.append(service.handle_whatsapp_message(phone, msg, today=sim_date))

    # Add natural baseline footfall on remaining eligible stock after WhatsApp orders
    promo_units_sold = sum(o.qty for o in cms.orders)
    promo_revenue = sum(o.total_inr for o in cms.orders)
    additional_natural_units = 0.0
    additional_natural_rev = 0.0
    for item in cms.inventory.values():
        days_left = item.days_left(sim_date)
        if days_left <= 0 or (item.is_medicine and item.prescription_required):
            continue
        rem_natural = min(float(item.qty), item.daily_velocity * days_left)
        additional_natural_units += rem_natural
        additional_natural_rev += rem_natural * item.mrp_inr

    # Include distributor return credit value recovered on Rx medicine (e.g., 85% credit note)
    distributor_return_recovered = 0.0
    for dec in daily_res["decisions"]:
        if dec["strategy"] == "distributor_return_escalation":
            item = cms.inventory[dec["item_id"]]
            distributor_return_recovered += round(item.qty * item.cost_price_inr * 0.85, 2)

    after_units_sold = min(float(baseline_sellable_units), promo_units_sold + additional_natural_units)
    after_sell_through_pct = round(
        (after_units_sold / max(baseline_sellable_units, 1)) * 100.0, 1
    )
    after_total_value = round(promo_revenue + additional_natural_rev + distributor_return_recovered, 2)
    inr_saved_over_baseline = round(after_total_value - baseline_expected_revenue, 2)

    expired_med_blocked = any(
        d["item_id"] == "pharma-expired-amox" and not d["can_offer_to_customers"]
        for d in daily_res["decisions"]
    )

    return {
        "simulation_date": sim_date.isoformat(),
        "stores_simulated": [s.name for s in cms.stores.values()],
        "baseline": {
            "eligible_near_expiry_units": baseline_sellable_units,
            "expected_units_sold": round(baseline_expected_sold, 1),
            "sell_through_rate_pct": baseline_sell_through_pct,
            "expected_revenue_inr": round(baseline_expected_revenue, 2),
        },
        "with_expiryguard": {
            "offers_sent_whatsapp": daily_res["offers_sent_count"],
            "orders_placed_via_whatsapp": len(cms.orders),
            "promo_units_sold": promo_units_sold,
            "total_units_sold_projected": round(after_units_sold, 1),
            "sell_through_rate_pct": after_sell_through_pct,
            "promo_revenue_inr": round(promo_revenue, 2),
            "distributor_return_recovered_inr": distributor_return_recovered,
            "total_value_recovered_inr": after_total_value,
            "net_inr_saved_vs_baseline": inr_saved_over_baseline,
            "escalations_triggered": daily_res["escalations_count"],
            "voice_calls_triggered": daily_res["voice_calls_count"],
            "expired_medicine_blocked": expired_med_blocked,
        },
        "credits": {
            "budget": credit_budget,
            "used": cms.credits_used,
            "remaining": cms.credits_remaining,
        },
    }


if __name__ == "__main__":
    summary = run_simulation()
    print(json.dumps(summary, indent=2, ensure_ascii=False))
