"""Deterministic security primitives: password hashing, API keys, HMAC signatures."""

from __future__ import annotations

import hashlib
import hmac
import secrets
from dataclasses import dataclass

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

_hasher = PasswordHasher()  # Argon2id with library defaults (RFC 9106 low-memory profile)

API_KEY_PREFIX = "dv"


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    try:
        return _hasher.verify(password_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def password_needs_rehash(password_hash: str) -> bool:
    return _hasher.check_needs_rehash(password_hash)


def validate_password_strength(password: str) -> None:
    if len(password) < 12:
        raise ValueError("Password must be at least 12 characters")
    if password.lower() == password or password.upper() == password or not any(
        c.isdigit() for c in password
    ):
        raise ValueError("Password must mix upper case, lower case and digits")


@dataclass(frozen=True)
class GeneratedKey:
    plaintext: str   # shown to the admin exactly once
    prefix: str      # stored, used to look the key up
    key_hash: str    # stored


def hash_api_key(plaintext: str, pepper: str) -> str:
    return hmac.new(pepper.encode(), plaintext.encode(), hashlib.sha256).hexdigest()


def generate_api_key(pepper: str, environment: str = "live") -> GeneratedKey:
    prefix = secrets.token_hex(6)                 # 12 hex chars, public lookup handle
    secret = secrets.token_urlsafe(32)            # 256 bits
    plaintext = f"{API_KEY_PREFIX}_{environment}_{prefix}_{secret}"
    return GeneratedKey(plaintext=plaintext, prefix=prefix,
                        key_hash=hash_api_key(plaintext, pepper))


def parse_api_key_prefix(plaintext: str) -> str | None:
    parts = plaintext.split("_", 3)
    if len(parts) != 4 or parts[0] != API_KEY_PREFIX or len(parts[2]) != 12:
        return None
    return parts[2]


def constant_time_equals(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode(), b.encode())


def generate_hmac_secret() -> str:
    return secrets.token_urlsafe(32)


def compute_signature(secret: str, method: str, path: str, timestamp: str, nonce: str,
                      body: bytes) -> str:
    """HMAC-SHA256 over ``METHOD\\nPATH\\nTIMESTAMP\\nNONCE\\nSHA256(body)`` (hex)."""
    body_hash = hashlib.sha256(body).hexdigest()
    message = "\n".join([method.upper(), path, timestamp, nonce, body_hash]).encode()
    return hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()


def new_csrf_token() -> str:
    return secrets.token_urlsafe(32)
