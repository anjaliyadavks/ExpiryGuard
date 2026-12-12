# ExpiryGuard

**ExpiryGuard** is a near-expiry retail automation system built around **Kipps CMS + Kipps WhatsApp Agent + Kipps Voice Agent**, orchestrated through **n8n** and a direct **REST API**. It supports **Pharmacies**, **Kirana / Grocery stores**, and **Bakeries** across **English, Hindi, and Telugu**.

## Architecture & Key Features

1. **Kipps CMS, Contacts & SQLite Persistence (`src/expiryguard/cms_client.py`, `src/expiryguard/storage.py`)**
   - Persists store rules, inventory batches, customer consent (`opted_in`), orders, escalations, dispatch logs, WhatsApp chat history, and daily idempotency keys in **SQLite** (`data/expiryguard.db`) with `threading.RLock()` concurrency protection.
   - Runs in **live Kipps API mode** (`KIPPS_MODE=live` with `KIPPS_API_KEY`, fail-fast if missing) or **sandbox mode** with a 1,000-credit budget tracker.

2. **Kipps WhatsApp Agent & Multilingual Router (`kipps/whatsapp_agent_prompt.md`, `src/expiryguard/agent_router.py`)**
   - **Store Owner**: CSV / invoice batch upload (`/api/v1/cms/upload-csv`), explicit `CONFIRM`, urgent alert acknowledgement (`ACK`), and weekly savings reports (`REPORT`).
   - **Customers**: Personalized near-expiry offers, reply parsing in **English, Hindi, and Telugu** (including localized script aliases like `दही` / `పెరుగు` / `पफ`), atomic stock reservation with **Pickup / Delivery** choice, instant `STOP` opt-out, and quality complaint escalation.

3. **Decision Engine, Idempotency & Webhook Security (`src/expiryguard/decision_engine.py`, `src/expiryguard/api_server.py`)**
   - Evaluates `days_left`, `qty`, `margin_pct`, and `daily_velocity` daily with **per-day idempotency** (no duplicate offers, escalations, or voice calls).
   - Enforces hard safety guardrails: **expired medicines & expired goods are NEVER offered**, **Rx medicines are never promoted via discounts** (routed to distributor returns or safe disposal), and discounts respect margin floors.
   - Supports **HMAC-SHA256 / Bearer webhook authentication** via `EXPIRYGUARD_WEBHOOK_SECRET`.
   - Triggers **Kipps Voice Agent** (`kipps/voice_agent_config.md`) for unacknowledged high-value items expiring within 48 hours.

4. **Interactive 3D Store Twin & WhatsApp Command Center (`src/expiryguard/dashboard.html`)**
   - Dedicated routes: `/dashboard`, `/3d-twin`, `/whatsapp`, `/n8n`, `/voice`, `/inventory`, `/escalations`, `/contacts`, `/endpoints`.
   - Live **Before vs. After Sell-Through & ₹ Saved** ROI chart, persistent WhatsApp chat history, CSV uploader modal, and 3D interactive retail shelves.

## Quick Start

Run the **1,000-credit multi-store simulation**:
```powershell
$env:PYTHONPATH = "src"
python -m expiryguard.simulator
```

Start the **ExpiryGuard 3D Command Center & REST API server**:
```powershell
$env:PYTHONPATH = "src"
python -m expiryguard.api_server
```
Open `http://127.0.0.1:8080/dashboard` (or `/3d-twin`, `/whatsapp`, `/endpoints`).

Run the **automated test suite**:
```powershell
$env:PYTHONPATH = "src"
python -m unittest discover -s tests -v
```
