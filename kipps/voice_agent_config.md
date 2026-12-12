# ExpiryGuard — Kipps Voice Agent Configuration (Bonus)

## Purpose
Trigger an automated outbound **Kipps Voice Agent** call to the store owner ONLY when:
1. An inventory batch is **within 48 hours of expiry** (`days_left <= 2`).
2. At-risk MRP value meets or exceeds `high_value_voice_threshold_inr` (default **₹1,000**).
3. The owner has **not acknowledged** the WhatsApp/Slack escalation (`owner_acknowledged == false`).

## Kipps Voice Speech & Tuning Settings
- **Languages**: Indian English (`en-IN`), Hindi (`hi-IN`), Telugu (`te-IN`) based on `store.default_language`
- **Smart Skills**:
  - Read currency naturally as *"one thousand two hundred rupees"* (not *"INR 1200"*).
  - Read dates naturally as *"14th December"* (not *"2026-12-14"*).
- **Tuning**:
  - Endpointing delay: `700 ms` (patient for noisy shop environments)
  - Interruption duration: `400 ms`

## Call Script
> "Namaste {{owner_name}}, this is ExpiryGuard calling from Kipps for {{store_name}}. You have {{urgent_items_count}} high-value item(s) expiring within 48 hours that haven't been acknowledged yet—for example, {{top_item_name}} worth {{top_item_value}} rupees. Would you like me to send a quick summary on WhatsApp and mark it acknowledged, or schedule a distributor return / flash clearance?"

## Built-in Voice Agent Functions
1. **WhatsApp Message Function**: While on the call, send the exact batch list + suggested action to `owner_phone` via Kipps WhatsApp Agent.
2. **Acknowledge Escalation API**: Call `/api/v1/kipps/webhook/whatsapp` with `{ "from": owner_phone, "text": "ACK" }` so no duplicate voice calls are placed.
3. **End Call**: Close politely once confirmed.
