"""JWT access tokens, and the one canonical form for a phone number."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import jwt

from app.config import get_settings

settings = get_settings()

ALGORITHM = "HS256"
TOKEN_TTL = timedelta(days=30)


# --------------------------------------------------------------------------
# tokens
# --------------------------------------------------------------------------


def create_access_token(user_id: int, role: str) -> str:
    now = datetime.now(timezone.utc)
    payload = {
        "sub": str(user_id),
        "role": role,
        "iat": int(now.timestamp()),
        "exp": int((now + TOKEN_TTL).timestamp()),
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm=ALGORITHM)


def decode_access_token(token: str) -> dict | None:
    try:
        return jwt.decode(token, settings.jwt_secret, algorithms=[ALGORITHM])
    except jwt.PyJWTError:
        return None


# --------------------------------------------------------------------------
# phone numbers
# --------------------------------------------------------------------------


def normalise_phone(raw: str) -> str:
    """Store one canonical form: 01712345678.

    The UI shows a +880 prefix next to the national number, and people paste
    +8801712345678, 8801712345678 or 01712345678 interchangeably.
    """
    digits = "".join(ch for ch in raw if ch.isdigit())
    if digits.startswith("880"):
        digits = digits[3:]
    if not digits.startswith("0"):
        digits = "0" + digits
    return digits
