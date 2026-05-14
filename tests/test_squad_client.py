"""Tests for SquadClient.

Uses unittest.mock to patch httpx.AsyncClient so no real network calls are made.
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from app.squad.client import SquadClient
from app.squad.exceptions import SquadAPIError


# ── Helpers ────────────────────────────────────────────────────────────────────

def _mock_response(status_code: int, body: dict) -> MagicMock:
    """Build a fake httpx.Response-like mock."""
    resp = MagicMock(spec=httpx.Response)
    resp.status_code = status_code
    resp.is_success = (200 <= status_code < 300)
    resp.json.return_value = body
    resp.text = json.dumps(body)
    return resp


# ── Tests ─────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_initiate_payment_returns_checkout_url() -> None:
    """initiate_payment should return the Squad response containing checkout_url."""
    checkout_url = "https://sandbox-pay.squadco.com/smoke_abc123"
    mock_body = {
        "status": 200,
        "success": True,
        "message": "Success",
        "data": {
            "checkout_url": checkout_url,
            "transaction_ref": "pay_abc123",
            "transaction_amount": 50000,
        },
    }

    squad = SquadClient()
    with patch.object(squad, "_request", new_callable=AsyncMock) as mock_req:
        mock_req.return_value = mock_body
        result = await squad.initiate_payment(
            email="test@squadtrust.io",
            amount_kobo=50000,
            transaction_ref="pay_abc123",
            callback_url="https://squadtrust.io/callback",
            customer_name="Test Buyer",
        )

    assert result["data"]["checkout_url"] == checkout_url
    assert result["status"] == 200
    mock_req.assert_called_once()
    call_args = mock_req.call_args
    assert call_args[0][0] == "POST"
    assert call_args[0][1] == "/transaction/initiate"
    body = call_args[0][2]
    assert body["amount"] == 50000
    assert body["currency"] == "NGN"


@pytest.mark.asyncio
async def test_verify_payment_returns_pending() -> None:
    """verify_payment should hit GET /transaction/verify/{ref}."""
    ref = "pay_abc123"
    mock_body = {
        "status": 200,
        "success": True,
        "data": {"transaction_ref": ref, "transaction_status": "pending"},
    }

    squad = SquadClient()
    with patch.object(squad, "_request", new_callable=AsyncMock) as mock_req:
        mock_req.return_value = mock_body
        result = await squad.verify_payment(ref)

    assert result["data"]["transaction_status"] == "pending"
    mock_req.assert_called_once_with("GET", f"/transaction/verify/{ref}")


@pytest.mark.asyncio
async def test_squad_raises_squad_api_error_on_4xx() -> None:
    """_request should raise SquadAPIError when Squad returns a non-2xx response."""
    squad = SquadClient()
    # We test _request directly here, patching the underlying httpx call
    fake_resp = _mock_response(401, {"status": 401, "message": "Unauthorized"})

    with patch("httpx.AsyncClient") as MockClient:
        mock_instance = MockClient.return_value.__aenter__.return_value
        mock_instance.request = AsyncMock(return_value=fake_resp)

        with pytest.raises(SquadAPIError) as exc_info:
            await squad._request("POST", "/transaction/initiate", {"email": "x@y.com", "amount": 100})

    assert exc_info.value.status_code == 401


@pytest.mark.asyncio
async def test_transfer_prefixes_merchant_id() -> None:
    """transfer() must always prefix transaction_reference with MERCHANT_ID_.

    Per SQUAD_REFERENCE.md §7.2 and §13 gotcha #4.
    """
    squad = SquadClient()
    captured_body: dict = {}

    async def fake_request(method: str, path: str, body: dict | None = None) -> dict:
        nonlocal captured_body
        captured_body = body or {}
        return {"status": 200, "success": True, "data": {}}

    with patch.object(squad, "_request", side_effect=fake_request):
        await squad.transfer(
            transaction_ref="myref123",
            amount_kobo=10000,
            bank_code="000013",
            account_number="0123456789",
            account_name="TEST USER",
        )

    assert captured_body["transaction_reference"].startswith("SBWCKYR7RP_")
    assert captured_body["amount"] == "10000"   # string, not int
    assert captured_body["currency_id"] == "NGN"


@pytest.mark.asyncio
async def test_create_dynamic_va_pool_sends_empty_body() -> None:
    """create_dynamic_va_pool must send {} as the body.

    Per SQUAD_REFERENCE.md §6.1: BVN and other fields cause a 400 on this endpoint.
    """
    squad = SquadClient()
    captured_body: dict | None = None

    async def fake_request(method: str, path: str, body: dict | None = None) -> dict:
        nonlocal captured_body
        captured_body = body
        return {"status": 200, "success": True, "data": {"virtual_account_number": "9999999999"}}

    with patch.object(squad, "_request", side_effect=fake_request):
        await squad.create_dynamic_va_pool(count=1)

    assert captured_body == {}
