"""Squad API async client.

All methods are thin async wrappers around Squad's REST endpoints.
Rules baked in per SQUAD_REFERENCE.md:
  - All amounts are integer Kobo (never float Naira).
  - transaction_reference is auto-generated via uuid4 when caller passes None.
  - Authorization: Bearer <key> on every request.
  - Raises SquadAPIError on non-2xx or network error.
  - DEBUG logs redact the Authorization header.
"""

from __future__ import annotations

import json
import logging
import uuid
from typing import Any

import httpx

from app.config import get_settings
from app.squad.exceptions import SquadAPIError

logger = logging.getLogger(__name__)

_settings = get_settings()


def _new_ref(prefix: str = "sq") -> str:
    """Generate a globally unique transaction reference."""
    return f"{prefix}_{uuid.uuid4().hex}"


class SquadClient:
    """Async Squad API client. Instantiate once and reuse."""

    def __init__(self) -> None:
        self._base_url = _settings.SQUAD_BASE_URL.rstrip("/")
        self._secret_key = _settings.SQUAD_SECRET_KEY
        self._merchant_id = _settings.SQUAD_MERCHANT_ID

        if not self._secret_key.startswith("sandbox_sk_"):
            logger.warning(
                "⚠️  SQUAD_SECRET_KEY does not start with 'sandbox_sk_'. "
                "Calls will fail against the sandbox endpoint."
            )

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._secret_key}",
            "Content-Type": "application/json",
        }

    async def _request(
        self,
        method: str,
        path: str,
        body: dict | None = None,
    ) -> dict[str, Any]:
        url = self._base_url + path
        logger.debug("Squad → %s %s body=%s", method, url, json.dumps(body) if body else "")

        async with httpx.AsyncClient(timeout=30.0) as client:
            try:
                resp = await client.request(
                    method,
                    url,
                    headers=self._headers(),
                    json=body,
                )
            except httpx.RequestError as exc:
                raise SquadAPIError(
                    f"Network error calling Squad: {exc}",
                    status_code=None,
                    response_body=None,
                ) from exc

        try:
            data = resp.json()
        except Exception:
            data = {"_raw": resp.text}

        logger.debug("Squad ← %s %s", resp.status_code, json.dumps(data)[:500])

        if not resp.is_success:
            message = data.get("message", str(data)) if isinstance(data, dict) else str(data)
            raise SquadAPIError(
                message,
                status_code=resp.status_code,
                response_body=data,
            )

        return data

    # ── Payment Gateway ────────────────────────────────────────────────────────

    async def initiate_payment(
        self,
        email: str,
        amount_kobo: int,
        transaction_ref: str | None = None,
        callback_url: str = "",
        customer_name: str = "",
    ) -> dict:
        """POST /transaction/initiate — returns data with checkout_url."""
        ref = transaction_ref or _new_ref("pay")
        return await self._request("POST", "/transaction/initiate", {
            "email": email,
            "amount": amount_kobo,
            "currency": "NGN",
            "initiate_type": "inline",
            "transaction_ref": ref,
            "callback_url": callback_url or _settings.FRONTEND_URL + "/callback",
            "customer_name": customer_name,
        })

    async def verify_payment(self, transaction_ref: str) -> dict:
        """GET /transaction/verify/{transaction_ref}."""
        return await self._request("GET", f"/transaction/verify/{transaction_ref}")

    # ── Dynamic Virtual Accounts ───────────────────────────────────────────────

    async def create_dynamic_va_pool(self, count: int = 1) -> list[dict]:
        """POST /virtual-account/create-dynamic-virtual-account `count` times.

        Per SQUAD_REFERENCE.md §6.1: body must be {} (empty) for plain pool addition.
        BVN, first_name, last_name are optional and must NOT be included unless needed.
        """
        results = []
        for _ in range(count):
            result = await self._request(
                "POST",
                "/virtual-account/create-dynamic-virtual-account",
                {},
            )
            results.append(result)
        return results

    async def initiate_dynamic_va(
        self,
        transaction_ref: str | None,
        amount_kobo: int,
        duration_seconds: int = 86400,
        email: str = "",
    ) -> dict:
        """POST /virtual-account/initiate-dynamic-virtual-account.

        Returns assigned virtual_account_number for the buyer to fund.
        Per SQUAD_REFERENCE.md §6.2: fields are amount, transaction_ref, duration, email.
        """
        ref = transaction_ref or _new_ref("esc")
        return await self._request(
            "POST",
            "/virtual-account/initiate-dynamic-virtual-account",
            {
                "amount": amount_kobo,
                "transaction_ref": ref,
                "duration": duration_seconds,
                "email": email,
            },
        )

    async def simulate_payment(
        self, virtual_account_number: str, amount_kobo: int
    ) -> dict:
        """POST /virtual-account/simulate/payment — sandbox only.

        Note: amount is a string in Kobo per SQUAD_REFERENCE.md §6.5.
        """
        return await self._request(
            "POST",
            "/virtual-account/simulate/payment",
            {
                "virtual_account_number": virtual_account_number,
                "amount": str(amount_kobo),
            },
        )

    # ── Payouts / Transfers ────────────────────────────────────────────────────

    async def lookup_account(self, bank_code: str, account_number: str) -> dict:
        """POST /payout/account/lookup.

        Always call this before transfer() and use the returned account_name.
        Per SQUAD_REFERENCE.md §7.1: fields are bank_code (6-digit) and account_number.
        """
        return await self._request(
            "POST",
            "/payout/account/lookup",
            {
                "bank_code": bank_code,
                "account_number": account_number,
            },
        )

    async def transfer(
        self,
        transaction_ref: str | None,
        amount_kobo: int,
        bank_code: str,
        account_number: str,
        account_name: str,
        remark: str = "SquadTrust escrow release",
    ) -> dict:
        """POST /payout/transfer.

        Per SQUAD_REFERENCE.md §7.2:
          - transaction_reference must be prefixed with merchant ID.
          - amount is a string in Kobo.
          - bank_code is 6-digit.
          - account_name must be verified via lookup_account first.
        """
        ref = transaction_ref or _new_ref(self._merchant_id)
        if not ref.startswith(self._merchant_id):
            ref = f"{self._merchant_id}_{ref}"

        return await self._request(
            "POST",
            "/payout/transfer",
            {
                "transaction_reference": ref,
                "amount": str(amount_kobo),
                "bank_code": bank_code,
                "account_number": account_number,
                "account_name": account_name,
                "currency_id": "NGN",
                "remark": remark,
            },
        )

    async def requery_transfer(self, transaction_ref: str) -> dict:
        """POST /payout/requery — MUST call this before retrying a 424."""
        return await self._request(
            "POST",
            "/payout/requery",
            {"transaction_reference": transaction_ref},
        )

    # ── Soft POS ───────────────────────────────────────────────────────────────

    async def verify_softpos(self, transaction_ref: str) -> dict:
        """GET /softpos/transaction/verify/{transaction_reference}."""
        return await self._request(
            "GET",
            f"/softpos/transaction/verify/{transaction_ref}",
        )
