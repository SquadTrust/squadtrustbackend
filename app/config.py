"""Application settings loaded from environment / .env file."""

from __future__ import annotations

import logging
import warnings
from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict

logger = logging.getLogger(__name__)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # ── Squad ──────────────────────────────────────────────────────────────────
    SQUAD_SECRET_KEY: str
    SQUAD_BASE_URL: str = "https://sandbox-api-d.squadco.com"
    SQUAD_MERCHANT_ID: str = "SBWCKYR7RP"

    # ── Database ───────────────────────────────────────────────────────────────
    DATABASE_URL: str  # postgresql+asyncpg://...

    # ── App ────────────────────────────────────────────────────────────────────
    FRONTEND_URL: str = "http://localhost:3000"
    WEBHOOK_STRICT_MODE: bool = False
    DEMO_OPERATOR_PASSWORD: str = "squadtrust_demo"

    # ── AI ─────────────────────────────────────────────────────────────────────
    ANTHROPIC_API_KEY: str = ""

    def validate_squad_key(self) -> None:
        """Warn loudly if the key prefix is wrong — prevents silent 401 loops."""
        if not self.SQUAD_SECRET_KEY.startswith("sandbox_sk_"):
            warnings.warn(
                "SQUAD_SECRET_KEY does not start with 'sandbox_sk_'. "
                "Production keys will fail against the sandbox endpoint. "
                "Update SQUAD_BASE_URL to the production URL if intentional.",
                stacklevel=2,
            )
            logger.warning(
                "⚠️  SQUAD_SECRET_KEY does not start with 'sandbox_sk_'. "
                "Set SQUAD_BASE_URL=https://api-d.squadco.com for production."
            )


@lru_cache
def get_settings() -> Settings:
    s = Settings()  # type: ignore[call-arg]
    s.validate_squad_key()
    return s
