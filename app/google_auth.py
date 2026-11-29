"""Verifying the ID token that "Sign in with Google" hands the browser.

The browser never tells us who it is — it forwards a JWT that Google signed,
and we check that signature ourselves against Google's published keys. Anything
the client claims outside that token is ignored, which is why the institutional
email rule below is enforced on the address inside the token rather than on
anything the frontend sends.
"""

from __future__ import annotations

import jwt
from jwt import PyJWKClient

from app.config import get_settings

# Google publishes the public halves of its signing keys here and rotates them,
# so the client refetches rather than pinning. It caches between calls.
GOOGLE_CERTS_URL = "https://www.googleapis.com/oauth2/v3/certs"
GOOGLE_ISSUERS = {"accounts.google.com", "https://accounts.google.com"}

_jwks: PyJWKClient | None = None


class GoogleAuthError(Exception):
    """The token was missing, malformed, expired, or not meant for us."""


class GoogleIdentity:
    """The handful of claims we actually use."""

    def __init__(self, sub: str, email: str, email_verified: bool, name: str | None):
        self.sub = sub
        self.email = email
        self.email_verified = email_verified
        self.name = name

    @property
    def domain(self) -> str:
        return self.email.rsplit("@", 1)[-1].lower()


def _client() -> PyJWKClient:
    global _jwks
    if _jwks is None:
        _jwks = PyJWKClient(GOOGLE_CERTS_URL, cache_keys=True)
    return _jwks


def verify_id_token(credential: str) -> GoogleIdentity:
    """Check Google's signature and that the token was issued for this app."""
    settings = get_settings()
    if not settings.google_client_id:
        raise GoogleAuthError("Google sign-in is not configured on this deployment")

    try:
        key = _client().get_signing_key_from_jwt(credential).key
        claims = jwt.decode(
            credential,
            key,
            algorithms=["RS256"],
            # A token minted for someone else's app must not work here.
            audience=settings.google_client_id,
            options={"require": ["exp", "iat", "aud", "iss", "sub"]},
        )
    except jwt.ExpiredSignatureError as exc:
        raise GoogleAuthError("That Google sign-in has expired — try again") from exc
    except jwt.InvalidAudienceError as exc:
        raise GoogleAuthError("That Google sign-in was issued for a different app") from exc
    except (jwt.PyJWTError, Exception) as exc:  # noqa: BLE001 - network errors too
        if isinstance(exc, GoogleAuthError):
            raise
        raise GoogleAuthError("Could not verify that Google sign-in") from exc

    if claims.get("iss") not in GOOGLE_ISSUERS:
        raise GoogleAuthError("That token was not issued by Google")

    email = (claims.get("email") or "").strip().lower()
    if not email:
        raise GoogleAuthError("That Google account has no email address")

    return GoogleIdentity(
        sub=str(claims["sub"]),
        email=email,
        email_verified=bool(claims.get("email_verified")),
        name=(claims.get("name") or "").strip() or None,
    )


def is_institutional_email(email: str) -> bool:
    """True for an address at a Bangladeshi academic domain.

    Tutors sign in with a university address so a guardian knows the person is
    a real student. The check is on the domain, not the whole string, so
    `someone@ac.bd.example.com` cannot slip through by ending with the right
    letters somewhere else.
    """
    suffix = get_settings().tutor_email_suffix.lower()
    if "@" not in email:
        return False
    domain = email.rsplit("@", 1)[-1].strip().lower().rstrip(".")
    return domain.endswith(suffix)
