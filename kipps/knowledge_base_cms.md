# ExpiryGuard — Kipps CMS Knowledge Base & Store Rules

This Knowledge Base is synced into **Kipps CMS** so both the Kipps WhatsApp Agent and Kipps Voice Agent enforce store-specific rules consistently.

## 1. Store Category Policies

### A. Pharmacy (`pharmacy`)
- **Expired Medicines**: Strictly illegal and unsafe to sell. Any item with `days_left <= 0` is blocked at both Decision Engine and Order API layers and escalated as `SAFE_DISPOSAL`.
- **Prescription (`Rx`) Medicines**: Promotional WhatsApp offers are **disabled** (`allow_rx_discounts = false`). Near-expiry Rx batches are evaluated for **Distributor Credit-Note Return** (`distributor_return_days`) or **Pharmacist Review**.
- **OTC & Wellness Consumables** (e.g., Vitamin D3, ORS, Bandages, Nutrition): Eligible for targeted discounts only when `days_left >= 3`, capped at `max_discount_pct` (default 25%) and `min_margin_floor_pct` (default 8%).

### B. Kirana / Grocery Store (`kirana`)
- **Categories**: Dairy (yogurt/dahi, paneer, milk), packaged snacks, biscuits, staples.
- **Strategy Tiers**:
  - `11-21 days left` & slow velocity -> `EARLY_BUNDLE` (up to 10% off)
  - `4-10 days left` -> `TARGETED_DISCOUNT` (up to 20% off)
  - `1-3 days left` -> `FLASH_CLEARANCE` (up to `max_discount_pct`, e.g., 35% off)
- **Customer Segments**: `daily_dairy`, `snack_lovers`, `family_shoppers`.

### C. Bakery (`bakery`)
- **Ultra-Short Shelf Life**: Cakes, pastries, puffs, loaves.
- **Strategy Tiers**:
  - `3-4 days left` -> `EARLY_BUNDLE` (15% off)
  - `2 days left` -> `TARGETED_DISCOUNT` (25% off)
  - `<= 1 day left` -> `FLASH_CLEARANCE` (up to 40% off, evening window) + **Donate unsold trays** escalation (`DONATE`) if remaining quantity exceeds 2.5x daily velocity.
- **Customer Segment**: `evening_bakery`.

## 2. Consent, Safety & Escalation Policy
- **Opt-In Required**: Only customers with `opted_in = true` in Kipps CMS receive offers.
- **Instant STOP**: Any opt-out keyword in English, Hindi, or Telugu sets `opted_in = false` immediately.
- **Daily Cap**: Maximum 2 proactive offer templates per customer per day to prevent fatigue and conserve messaging credits.
- **Human Escalation Channels**: Kipps WhatsApp alert to `owner_phone` + optional Slack webhook.
- **Kipps Voice Trigger**: Triggered automatically when high-value stock (`at_risk_mrp_inr >= high_value_voice_threshold_inr`, default ₹1,000) is within **48 hours** of expiry and `owner_acknowledged == false`.
