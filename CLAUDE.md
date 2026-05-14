# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Squad API — Three Universal Gotchas

1. **Sandbox key prefix:** `Authorization: Bearer <SQUAD_SECRET_KEY>` where the key must start with `sandbox_sk_`. Production keys (`sk_`) return silent 401s. `SquadClient.__init__` must log a warning if the key doesn't start with `sandbox_sk_`.
2. **Kobo everywhere:** All amounts to Squad APIs are integers in Kobo. ₦100 = `10000`. Use `int(amount_naira * 100)`. Never pass floats. The DB column is `amount_kobo (bigint)` — Naira never touches the database.
3. **Unique `transaction_reference`:** Use `f"{prefix}_{uuid4().hex}"`. Never reuse, never retry with the same ref — generate a fresh one. If Squad returns HTTP 400 for duplicate ref, regenerate and retry once.

---

## Stack

FastAPI · SQLAlchemy 2.0 (async) · Alembic · PostgreSQL 15 · Pydantic v2 · httpx (async) · uvicorn

## Project Layout

```
app/
  main.py              — FastAPI app entry, /health endpoint
  config.py            — pydantic-settings, loads .env
  db.py                — SQLAlchemy engine + async session dependency
  models/              — SQLAlchemy ORM models
  schemas/             — Pydantic request/response models
  routers/             — FastAPI routers (escrow, softpos, trust, loans, webhooks, merchants)
  services/
    escrow.py          — Escrow business logic
    ai_verifier.py     — Delivery verification via Claude API
    trust_score.py     — Trust Score heuristic engine
    prompts/           — LLM prompt templates
  squad/
    client.py          — SquadClient: single integration point for all Squad API calls
    exceptions.py      — SquadAPIError
alembic/               — DB migrations
scripts/
  seed_demo.py         — Wipes dev DB, seeds Aisha/Tunde/Chioma + chat scenarios
tests/
docker-compose.yml     — Postgres 15 + API
.env.example
```

## Key Architectural Rules

**SquadClient is the only Squad API caller.** No router or service calls Squad endpoints directly — all calls go through `app/squad/client.py`. This enforces Kobo validation and ref uniqueness in one place.

**Transfer flow requires account lookup first.** Before every `squad.transfer()` call, run `squad.lookup_account(bank_code, account_number)` and use the returned `account_name` in the transfer payload. Squad rejects transfers where the name doesn't match.

**Webhook handler always returns HTTP 200.** Squad expects 200 even on processing errors. Log failures internally; never return 4xx to Squad's webhook.

**AI verifier has an 8-second timeout.** On timeout, return `verdict="needs_human_review"` with a clear message. Never block the escrow flow on a slow LLM.

**Idempotency via transaction_ref.** The `/softpos/confirm` endpoint must be idempotent — mobile app retries on reconnect. Use `transaction_ref` as the idempotency key; ignore duplicate confirms for refs already in `success` status.

## Running Locally

```bash
cp .env.example .env
# fill in SQUAD_SECRET_KEY=sandbox_sk_...
docker compose up
```

Health check: `curl http://localhost:8000/health` should return `{"status":"ok","squad_sandbox":true,"db":true}`

Apply migrations: `docker compose exec api alembic upgrade head`

Run tests: `docker compose exec api pytest`

Run single test: `docker compose exec api pytest tests/test_escrow.py::test_create_escrow_returns_va_number -v`

Seed demo data: `docker compose exec api python scripts/seed_demo.py`

## Environment Variables

| Variable | Description |
|----------|-------------|
| `SQUAD_SECRET_KEY` | Must start with `sandbox_sk_` |
| `SQUAD_BASE_URL` | Default: `https://sandbox-api-d.squadco.com` |
| `DATABASE_URL` | PostgreSQL connection string |
| `FRONTEND_URL` | Used to build `payment_url` in escrow responses |
| `ANTHROPIC_API_KEY` | For ai_verifier and trust score explanation |
| `WEBHOOK_STRICT_MODE` | `false` in dev — when `true`, rejects invalid Squad webhook signatures |
| `DEMO_OPERATOR_PASSWORD` | Auth for `/admin/demo-control` |

## Trust Score Components

Weights sum to 1.0:
1. Fulfillment Rate — 0.35 (released / total completed, txns > 24h old)
2. Transaction Velocity — 0.20 (log-scaled, last 30 days)
3. Refund Rate — 0.15 (1 − refunded/total)
4. Soft POS Volume — 0.15 (log-scaled Naira, last 30 days)
5. Chat Sentiment Average — 0.10 (avg of `buyer_sentiment_score` last 20 logs)
6. Account Age — 0.05 (days since registration, capped at 90 days for full points)

Loan tiers: <500 → ₦0 | 500–699 → ₦25k | 700–849 → ₦100k | 850–949 → ₦500k | 950+ → ₦2M

## AI Model

Use `claude-sonnet-4-20250514` via Anthropic API for:
- Delivery verification (`ai_verifier.py`)
- Trust score plain-English explanation (`trust_score.py`)
- Buyer sentiment scoring (fallback from vaderSentiment for Pidgin/Yoruba)
