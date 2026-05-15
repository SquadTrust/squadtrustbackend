"""SquadTrust FastAPI application entrypoint."""

from __future__ import annotations

import logging

import httpx
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text

from app.config import get_settings
from app.db import AsyncSessionLocal
from app.routers import escrow, loans, merchants, softpos, trust, webhooks
from app.schemas.health import HealthResponse

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)

settings = get_settings()

app = FastAPI(
    title="SquadTrust API",
    description="AI-driven merchant orchestration platform for Squad Hackathon 3.0",
    version="0.1.0",
    docs_url="/docs",
    redoc_url="/redoc",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ── Routers ────────────────────────────────────────────────────────────────────
app.include_router(merchants.router)
app.include_router(escrow.router)
app.include_router(softpos.router)
app.include_router(trust.router)
app.include_router(loans.router)
app.include_router(webhooks.router)

# Import demo router (late to avoid circular)
try:
    from app.routers import demo as demo_module
    app.include_router(demo_module.router)
except ImportError:
    pass  # Demo router is optional



# ── Health ─────────────────────────────────────────────────────────────────────
@app.get("/health", response_model=HealthResponse, tags=["meta"])
async def health() -> HealthResponse:
    """Liveness + readiness check.

    Returns:
        squad_sandbox: True if Squad sandbox returns 401 (key auth) or 200 — i.e. reachable.
        db: True if Postgres is accepting connections.
    """
    # 1. DB ping
    db_ok = False
    try:
        async with AsyncSessionLocal() as session:
            await session.execute(text("SELECT 1"))
        db_ok = True
    except Exception:
        logging.getLogger(__name__).exception("DB health check failed")

    # 2. Squad sandbox reachability
    squad_ok = False
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.get(
                f"{settings.SQUAD_BASE_URL}/transaction/verify/healthcheck",
                headers={"Authorization": f"Bearer {settings.SQUAD_SECRET_KEY}"},
            )
        # Any response < 500 means the endpoint is reachable and our key was processed
        squad_ok = resp.status_code < 500
    except Exception:
        logging.getLogger(__name__).warning("Squad sandbox unreachable during health check")

    return HealthResponse(
        status="ok" if (db_ok and squad_ok) else "degraded",
        squad_sandbox=squad_ok,
        db=db_ok,
    )


@app.get("/", tags=["meta"])
async def root() -> dict:
    return {"service": "SquadTrust API", "version": "0.1.0", "docs": "/docs"}
