from datetime import UTC, datetime, timedelta
import hashlib
import secrets
from typing import Any

import jwt
from pwdlib import PasswordHash
from pwdlib.hashers.argon2 import Argon2Hasher

from app.core.config import settings

# OWASP baseline Argon2id parameters tuned to remain responsive on modest CPUs
password_hash = PasswordHash(
    (
        Argon2Hasher(
            time_cost=2,
            memory_cost=19456,
            parallelism=1,
        ),
    )
)


def hash_password(plain_password: str) -> str:
    """Hash a plaintext password using Argon2id."""
    return password_hash.hash(plain_password)


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Verify a plaintext password against a stored Argon2id hash."""
    return password_hash.verify(plain_password, hashed_password)


def hash_token(raw_value: str) -> str:
    """Return a SHA-256 hex digest for storing one-time codes and refresh tokens."""
    return hashlib.sha256(raw_value.encode("utf-8")).hexdigest()


def generate_numeric_code(length: int = 6) -> str:
    """Generate a cryptographically random numeric verification code."""
    upper = 10**length
    return f"{secrets.randbelow(upper):0{length}d}"


def create_token(
    subject: str,
    token_type: str,
    expires_delta: timedelta,
    extra_claims: dict[str, Any] | None = None,
) -> str:
    """Create a signed JWT token."""
    now = datetime.now(UTC)
    payload: dict[str, Any] = {
        "sub": subject,
        "type": token_type,
        "jti": secrets.token_hex(16),
        "iat": now,
        "exp": now + expires_delta,
    }
    if extra_claims:
        payload.update(extra_claims)
    return jwt.encode(payload, settings.jwt_secret_key, algorithm=settings.jwt_algorithm)


def decode_token(token: str) -> dict[str, Any]:
    """Decode and validate a signed JWT token."""
    return jwt.decode(
        token,
        settings.jwt_secret_key,
        algorithms=[settings.jwt_algorithm],
    )
