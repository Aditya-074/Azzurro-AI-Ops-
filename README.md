# Azzurro Hotel Ops • AI Command Center

Autonomous hotel operations agent and real-time management dashboard built in Python for the **CBIT PTE LTD Developer Trial**.

## Features
- **Autonomous Operations Engine (`hotel_runner.py`):** Reconciles live `/rooms`, hourly `/bookings`, and `/events` streams; assigns arriving guests without moving staying guests; schedules up to 2 cleaners (4h SLA) and 1 repair tech (2h SLA).
- **Rules & NLP Engine (`rules_engine.py`):** Enforces `step_free` (Floor 1), room size upgrades (`single < double < family`), guest comments (`floor N or higher`, `top floor`, `quiet`, `bigger bed`), multilingual message classification across all 8 topics, strict refund/safety escalation, and optional Gemini API refinement.
- **Rate-Limited API Client (`api_client.py`):** Sliding-window rate limiter (`<= 4 req/s`) with automatic retries on `429`/`5xx` and clean `410 Gone` end-of-day handling.
- **Live Command Center UI (`dashboard.html` + `app.py`):** 4-floor interactive room matrix, mid-day notice alert banner, Auto-Pilot toggle, and one-click manual overrides.

## Setup & Run
1. Copy `.env.example` to `.env` and set your `HOTEL_API_KEY`:
   ```powershell
   copy .env.example .env
   ```
2. Start the agent and dashboard:
   ```powershell
   python app.py
   ```
3. Open `http://127.0.0.1:8000` in your browser.

## Run Tests
```powershell
python -m unittest test_hotel_ops.py -v
```
