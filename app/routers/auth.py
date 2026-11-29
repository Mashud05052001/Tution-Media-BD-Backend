"""Authentication — Google, and only Google.

There is no password and no SMS code. An account exists because a Google token
said so, which means the one credential this API trusts is a JWT Google signed
and we verified. Phone numbers are still part of the product, but they are a
contact detail on a profile now, not a way in.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, HTTPException, status
from sqlalchemy import select

from app.config import get_settings
from app.deps import CurrentUser, DbSession
from app.google_auth import GoogleAuthError, is_institutional_email, verify_id_token
from app.models import GuardianProfile, Role, TutorProfile, User
from app.schemas import GoogleSignIn, MeOut, TokenOut
from app.security import create_access_token

log = logging.getLogger(__name__)
settings = get_settings()

router = APIRouter(prefix="/auth", tags=["auth"])


def _profile_for(user: User) -> GuardianProfile | TutorProfile:
    return (
        TutorProfile(user_id=user.id)
        if user.role is Role.tutor
        else GuardianProfile(user_id=user.id)
    )


def _issue(user: User, *, is_new: bool = False) -> TokenOut:
    return TokenOut(
        access_token=create_access_token(user.id, user.role.value),
        role=user.role,
        user_id=user.id,
        is_new=is_new,
    )


def _require_institutional_email(email: str) -> None:
    """Tutors must sign in with a university address.

    Enforced here rather than in the browser: the check is on the address
    inside the token Google signed, so a caller cannot choose what it sees.
    """
    if not is_institutional_email(email):
        suffix = settings.tutor_email_suffix
        # Deliberately does not echo the address back: the person knows which
        # account they just used, and naming it makes the message read like an
        # accusation rather than an explanation.
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "Tutor accounts need a verified institutional email. Please sign in "
            f"with your university address ending in {suffix} — for example, "
            "abc@sust.ac.bd. If you believe this is a mistake, please contact "
            "support.",
        )


@router.post("/google", response_model=TokenOut)
def google_sign_in(body: GoogleSignIn, db: DbSession) -> TokenOut:
    """Sign in, or sign up, with a Google ID token.

    Accounts are keyed on Google's stable `sub` rather than on the email
    address, because an address can be reassigned between people while the
    `sub` cannot.
    """
    if not settings.google_configured:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Google sign-in is not configured on this deployment",
        )

    try:
        identity = verify_id_token(body.credential)
    except GoogleAuthError as exc:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, str(exc)) from exc

    if not identity.email_verified:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "That Google account's email address is not verified",
        )

    user = db.scalar(select(User).where(User.google_sub == identity.sub))

    if user is not None:
        # Re-checked on every sign-in, not just at signup, so a tutor who
        # moves off their university address stops qualifying.
        if user.role is Role.tutor:
            _require_institutional_email(identity.email)
        # Keep the address current — people do change them at Google.
        user.email = identity.email
        db.commit()
        return _issue(user)

    if body.role is None:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            "No account for that Google address — sign up first",
        )

    if body.role is Role.tutor:
        _require_institutional_email(identity.email)

    user = User(
        full_name=identity.name or identity.email.split("@")[0],
        role=body.role,
        email=identity.email,
        google_sub=identity.sub,
    )
    db.add(user)
    db.flush()  # assigns user.id before the profile row references it
    db.add(_profile_for(user))
    db.commit()

    log.info("google signup: user=%s role=%s", user.id, user.role.value)
    return _issue(user, is_new=True)


def _me_out(user: User) -> MeOut:
    return MeOut(
        id=user.id,
        phone=user.phone,
        full_name=user.full_name,
        email=user.email,
        role=user.role,
        created_at=user.created_at,
    )


@router.get("/me", response_model=MeOut)
def me(user: CurrentUser) -> MeOut:
    return _me_out(user)
