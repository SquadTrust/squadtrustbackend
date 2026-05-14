# Squad Sandbox Smoke Test Results
Run at: 2026-05-14T00:31:10.701714+00:00
Key prefix: sandbox_sk_*** (last 4 chars: fd64)

## Endpoint Status
| Endpoint | Status | Notes |
|---|---|---|
| POST /transaction/initiate | PASS | checkout_url returned |
| GET /transaction/verify | PASS | Transaction found (Pending — expected) |
| POST /virtual-account/create-dynamic-virtual-account | FAIL | No account allocation yet, please contact support |
| POST /payout/account/lookup | PASS | HTTP 400 — endpoint reachable, fake account rejected as expected: Merchant not eligible to use this endpoint |

## Action Items
- Test 3 (Dynamic VA): No account allocation yet, please contact support

## Raw Output
```

=== TEST 1: Payment Gateway Initiate ===
  → POST https://sandbox-api-d.squadco.com/transaction/initiate
  → Body: {
    "email": "test@squadtrust.io",
    "amount": 50000,
    "currency": "NGN",
    "initiate_type": "inline",
    "transaction_ref": "smoke_089b609a0fd9419883ca46c1988931c7",
    "callback_url": "https://squadtrust.io/callback",
    "customer_name": "Smoke Test Buyer"
}
  ← Status: 200
  ← Body:   {
    "status": 200,
    "success": true,
    "message": "Success",
    "data": {
        "merchant_info": {
            "merchant_name": "squadtrust",
            "merchant_id": "SBWCKYR7RP"
        },
        "currency": "NGN",
        "recurring": {
            "type": 0
        },
        "is_recurring": false,
        "callback_url": "https://squadtrust.io/callback",
        "transaction_ref": "smoke_089b609a0fd9419883ca46c1988931c7",
        "transaction_amount": 50000,
        "authorized_channels": [
            "card",
            "bank"
        ],
        "checkout_url": "https://sandbox-pay.squadco.com/smoke_089b609a0fd9419883ca46c1988931c7",
        "allow_recurring": false,
        "bank_list": [
            {
                "code": "058",
                "name": "GTB",
                "description": "Guaranty Trust Bank Ltd (GTB)"
            },
            {
                "code": "100004",
                "name": "OPay",
                "description": "OPay Digital Banking (OPay)"
            }
        ]
    }
}
  Checkout URL: https://sandbox-pay.squadco.com/smoke_089b609a0fd9419883ca46c1988931c7
✅ PASS

=== TEST 2: Payment Verify ===
  → GET https://sandbox-api-d.squadco.com/transaction/verify/smoke_089b609a0fd9419883ca46c1988931c7
  ← Status: 200
  ← Body:   {
    "status": 200,
    "success": true,
    "message": "Success",
    "data": {
        "transaction_amount": 50000,
        "transaction_ref": "smoke_089b609a0fd9419883ca46c1988931c7",
        "email": "test@squadtrust.io",
        "transaction_status": "pending",
        "transaction_currency_id": "NGN",
        "created_at": "2026-05-14T01:31:07.963",
        "transaction_type": "none",
        "merchant_name": "squadtrust",
        "merchant_business_name": "squadtrust",
        "merchant_email": "abimbolaobafisayo@gmail.com",
        "meta": {},
        "fee": 5,
        "merchant_amount": 49500
    }
}
✅ PASS

=== TEST 3: Dynamic Virtual Account ===
  (Note: requires sandbox merchant profiling/KYC — failure here may need help@squadco.com)
  → POST https://sandbox-api-d.squadco.com/virtual-account/create-dynamic-virtual-account
  ← Status: 400
  ← Body:   {
    "status": 400,
    "success": false,
    "message": "No account allocation yet, please contact support",
    "data": {}
}
❌ FAIL: No account allocation yet, please contact support

=== TEST 4: Account Lookup ===
  → POST https://sandbox-api-d.squadco.com/payout/account/lookup
  → Body: {
    "bank_code": "000013",
    "account_number": "0123456789"
}
  ← Status: 400
  ← Body:   {
    "status": 400,
    "success": false,
    "message": "Merchant not eligible to use this endpoint",
    "data": {}
}
✅ PASS (HTTP 400 — endpoint reachable, fake account rejected)

=====================================
SMOKE TEST SUMMARY
=====================================
Test 1 (Payment Initiate)           PASS  checkout_url returned
Test 2 (Payment Verify)             PASS  Transaction found (Pending — expected)
Test 3 (Dynamic VA)                 FAIL  No account allocation yet, please contact support
Test 4 (Account Lookup)             PASS  HTTP 400 — endpoint reachable, fake account rejected as expected: Merchant not eligible to use this endpoint

```
