import json
import os
import re
import sys
from datetime import datetime, timezone
from io import StringIO
from uuid import uuid4

# Force UTF-8 output on Windows terminals that default to cp1252
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

import requests
from dotenv import load_dotenv

# ── ANSI colours ─────────────────────────────────────────────────────────────
RED   = "\033[91m"
GREEN = "\033[92m"
RESET = "\033[0m"

BASE_URL = "https://sandbox-api-d.squadco.com"

# ── Capture stdout so we can embed it in SMOKE_TEST_RESULTS.md ───────────────
_log_buffer = StringIO()

def log(msg: str = ""):
    print(msg)
    _log_buffer.write(msg + "\n")


def write_results(key: str, results: dict):
    now = datetime.now(timezone.utc).isoformat()
    key_suffix = key[-4:] if len(key) >= 4 else "????"

    endpoint_map = {
        "Test 1 (Payment Initiate)": "POST /transaction/initiate",
        "Test 2 (Payment Verify)":   "GET /transaction/verify",
        "Test 3 (Dynamic VA)":       "POST /virtual-account/create-dynamic-virtual-account",
        "Test 4 (Account Lookup)":   "POST /payout/account/lookup",
    }

    rows = []
    action_items = []
    for label, (passed, note) in results.items():
        endpoint = endpoint_map.get(label, label)
        rows.append(f"| {endpoint} | {'PASS' if passed else 'FAIL'} | {note} |")
        if not passed:
            action_items.append(f"- {label}: {note}")

    action_items_str = "\n".join(action_items) if action_items else "- None — all endpoints passed ✅"
    raw_clean = re.sub(r"\033\[[0-9;]*m", "", _log_buffer.getvalue())

    md = f"""# Squad Sandbox Smoke Test Results
Run at: {now}
Key prefix: sandbox_sk_*** (last 4 chars: {key_suffix})

## Endpoint Status
| Endpoint | Status | Notes |
|---|---|---|
{chr(10).join(rows)}

## Action Items
{action_items_str}

## Raw Output
```
{raw_clean}
```
"""
    with open("SMOKE_TEST_RESULTS.md", "w", encoding="utf-8") as f:
        f.write(md)


# ── Key loading ───────────────────────────────────────────────────────────────
load_dotenv()
key = os.getenv("SQUAD_SECRET_KEY", "")

if not key:
    sys.exit(
        "ERROR: Create a .env file in this directory with:\n"
        "  SQUAD_SECRET_KEY=sandbox_sk_..."
    )

if not key.startswith("sandbox_sk_"):
    sys.exit(
        "ERROR: Key must start with 'sandbox_sk_'. "
        "Production keys will fail against the sandbox endpoint."
    )


# ── SquadCaller ───────────────────────────────────────────────────────────────
class SquadCaller:
    def call(self, method: str, path: str, body: dict | None = None):
        url = BASE_URL + path
        headers = {
            "Authorization": f"Bearer {key}",
            "Content-Type":  "application/json",
        }

        log(f"  → {method} {url}")
        if body:
            log(f"  → Body: {json.dumps(body, indent=4)}")

        try:
            resp = requests.request(method, url, headers=headers, json=body, timeout=15)
        except requests.exceptions.RequestException as exc:
            return None, str(exc)

        try:
            parsed = resp.json()
        except Exception:
            parsed = {"_raw": resp.text}

        log(f"  ← Status: {resp.status_code}")
        log(f"  ← Body:   {json.dumps(parsed, indent=4)}")

        if resp.status_code == 401:
            log(
                f"\n{RED}AUTH FAILED — verify the key starts with sandbox_sk_ and is active.\n"
                f"Check Squad merchant dashboard → API & Webhooks → Sandbox keys.{RESET}\n"
            )
            # Write whatever results we have so far before exiting
            write_results(key, results)
            sys.exit(1)

        return resp.status_code, parsed


squad   = SquadCaller()
results: dict[str, tuple[bool, str]] = {}


# ── Test 1 — Payment Gateway Initiate ────────────────────────────────────────
log("\n=== TEST 1: Payment Gateway Initiate ===")
t1_ref = f"smoke_{uuid4().hex}"
try:
    status, body = squad.call("POST", "/transaction/initiate", {
        "email":           "test@squadtrust.io",
        "amount":          50000,
        "currency":        "NGN",
        "initiate_type":   "inline",
        "transaction_ref": t1_ref,
        "callback_url":    "https://squadtrust.io/callback",
        "customer_name":   "Smoke Test Buyer",
    })
    if status is None:
        results["Test 1 (Payment Initiate)"] = (False, f"Network error: {body}")
        log(f"❌ FAIL: {body}")
    elif status == 200 and isinstance(body, dict):
        data = body.get("data", body)
        checkout_url = (
            data.get("checkout_url")
            or data.get("checkoutUrl")
            or data.get("link")
        )
        if checkout_url:
            log(f"  Checkout URL: {checkout_url}")
            results["Test 1 (Payment Initiate)"] = (True, "checkout_url returned")
            log(f"{GREEN}✅ PASS{RESET}")
        else:
            results["Test 1 (Payment Initiate)"] = (False, "200 but no checkout_url in response")
            log("❌ FAIL: 200 but no checkout_url in response")
    else:
        msg = body.get("message", str(body)) if isinstance(body, dict) else str(body)
        results["Test 1 (Payment Initiate)"] = (False, f"HTTP {status}: {msg}")
        log(f"❌ FAIL: HTTP {status}: {msg}")
except Exception as exc:
    results["Test 1 (Payment Initiate)"] = (False, str(exc))
    log(f"❌ FAIL: {exc}")


# ── Test 2 — Verify Transaction ───────────────────────────────────────────────
log("\n=== TEST 2: Payment Verify ===")
try:
    status, body = squad.call("GET", f"/transaction/verify/{t1_ref}")
    if status is None:
        results["Test 2 (Payment Verify)"] = (False, f"Network error: {body}")
        log(f"❌ FAIL: {body}")
    elif status == 200:
        results["Test 2 (Payment Verify)"] = (True, "Transaction found (Pending — expected)")
        log(f"{GREEN}✅ PASS{RESET}")
    else:
        msg = body.get("message", str(body)) if isinstance(body, dict) else str(body)
        results["Test 2 (Payment Verify)"] = (False, f"HTTP {status}: {msg}")
        log(f"❌ FAIL: HTTP {status}: {msg}")
except Exception as exc:
    results["Test 2 (Payment Verify)"] = (False, str(exc))
    log(f"❌ FAIL: {exc}")


# ── Test 3 — Dynamic Virtual Account ─────────────────────────────────────────
log("\n=== TEST 3: Dynamic Virtual Account ===")
log("  (Note: requires sandbox merchant profiling/KYC — failure here may need help@squadco.com)")
t3_identifier = f"squadtrust_test_{uuid4().hex[:8]}"
try:
    # Per SQUAD_REFERENCE.md §6.1: endpoint only accepts first_name, last_name,
    # and beneficiary_account (all optional). BVN is NOT accepted here.
    # Send {} for a plain pool addition (most common case).
    status, body = squad.call("POST", "/virtual-account/create-dynamic-virtual-account", {})
    if status is None:
        results["Test 3 (Dynamic VA)"] = (False, f"Network error: {body}")
        log(f"❌ FAIL: {body}")
    elif status == 200:
        results["Test 3 (Dynamic VA)"] = (True, "Virtual account created")
        log(f"{GREEN}✅ PASS{RESET}")
    else:
        msg = body.get("message", str(body)) if isinstance(body, dict) else str(body)
        note = msg
        if any(kw in msg.lower() for kw in ("profile", "kyc", "activated", "onboard", "tier")):
            note = f"{msg} → Email help@squadco.com to activate sandbox merchant profiling"
        results["Test 3 (Dynamic VA)"] = (False, note)
        log(f"❌ FAIL: {note}")
except Exception as exc:
    results["Test 3 (Dynamic VA)"] = (False, str(exc))
    log(f"❌ FAIL: {exc}")


# ── Test 4 — Account Lookup ───────────────────────────────────────────────────
log("\n=== TEST 4: Account Lookup ===")
try:
    # Squad's "bank_code" field expects the 6-digit NIP/NUBAN code, not the 3-char sort code
    # GTBank NIP code: "000013"; fake account number to confirm endpoint is reachable
    status, body = squad.call("POST", "/payout/account/lookup", {
        "bank_code":      "000013",
        "account_number": "0123456789",
    })
    if status is None:
        results["Test 4 (Account Lookup)"] = (False, f"Network error: {body}")
        log(f"❌ FAIL: {body}")
    elif status == 200:
        results["Test 4 (Account Lookup)"] = (True, "Endpoint reachable and responded")
        log(f"{GREEN}✅ PASS{RESET}")
    elif status in (400, 404, 422):
        # A meaningful rejection of the fake account confirms the endpoint works
        msg = body.get("message", str(body)) if isinstance(body, dict) else str(body)
        results["Test 4 (Account Lookup)"] = (
            True,
            f"HTTP {status} — endpoint reachable, fake account rejected as expected: {msg}",
        )
        log(f"{GREEN}✅ PASS{RESET} (HTTP {status} — endpoint reachable, fake account rejected)")
    else:
        msg = body.get("message", str(body)) if isinstance(body, dict) else str(body)
        results["Test 4 (Account Lookup)"] = (False, f"HTTP {status}: {msg}")
        log(f"❌ FAIL: HTTP {status}: {msg}")
except Exception as exc:
    results["Test 4 (Account Lookup)"] = (False, str(exc))
    log(f"❌ FAIL: {exc}")


# ── Summary ───────────────────────────────────────────────────────────────────
log("\n=====================================")
log("SMOKE TEST SUMMARY")
log("=====================================")
for label, (passed, note) in results.items():
    icon = f"{GREEN}PASS{RESET}" if passed else f"{RED}FAIL{RESET}"
    log(f"{label:<35} {icon}  {note}")

write_results(key, results)
log("\nResults written to SMOKE_TEST_RESULTS.md")
