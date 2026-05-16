"""Password hashing using stdlib pbkdf2_hmac — no external dependencies."""

from __future__ import annotations

import hashlib
import secrets

_ALGO = "sha256"
_ITERATIONS = 260_000
_SEP = "$"


def hash_password(plain: str) -> str:
    salt = secrets.token_hex(16)
    key = hashlib.pbkdf2_hmac(_ALGO, plain.encode(), salt.encode(), _ITERATIONS).hex()
    return f"pbkdf2{_SEP}{_ALGO}{_SEP}{_ITERATIONS}{_SEP}{salt}{_SEP}{key}"


def verify_password(plain: str, stored: str) -> bool:
    try:
        _, algo, iters_str, salt, stored_key = stored.split(_SEP)
        key = hashlib.pbkdf2_hmac(algo, plain.encode(), salt.encode(), int(iters_str)).hex()
        return secrets.compare_digest(key, stored_key)
    except Exception:
        return False
