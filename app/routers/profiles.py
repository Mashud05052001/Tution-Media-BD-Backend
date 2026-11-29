"""Tutor teaching profile and guardian account settings."""

from __future__ import annotations

from fastapi import APIRouter

from app.deps import CurrentGuardian, CurrentTutor, DbSession
from app.schemas import (
    GuardianProfileIn,
    GuardianProfileOut,
    TutorProfileIn,
    TutorProfileOut,
)
from app.security import normalise_phone
from app.services import get_or_create_area, get_or_create_areas, get_or_create_subjects

router = APIRouter(prefix="/profiles", tags=["profiles"])


def _tutor_out(tutor) -> TutorProfileOut:
    return TutorProfileOut(
        user_id=tutor.user_id,
        full_name=tutor.user.full_name,
        phone=tutor.user.phone,
        institution=tutor.institution,
        experience_years=tutor.experience_years,
        bio=tutor.bio,
        gender=tutor.gender,
        rate_from=tutor.rate_from,
        rate_to=tutor.rate_to,
        travel_km=tutor.travel_km,
        free_days=tutor.free_days or [],
        times_of_day=tutor.times_of_day or [],
        classes=tutor.classes or [],
        curricula=tutor.curricula or [],
        rating=float(tutor.rating) if tutor.rating is not None else None,
        review_count=tutor.review_count,
        subjects=sorted(s.name for s in tutor.subjects),
        areas=sorted(a.name for a in tutor.areas),
    )


@router.get("/tutor", response_model=TutorProfileOut)
def get_tutor_profile(tutor: CurrentTutor):
    return _tutor_out(tutor)


@router.put("/tutor", response_model=TutorProfileOut)
def update_tutor_profile(body: TutorProfileIn, db: DbSession, tutor: CurrentTutor):
    data = body.model_dump(exclude_unset=True)

    # These live on the user row, not the profile.
    if "full_name" in data:
        tutor.user.full_name = data.pop("full_name")
    if "phone" in data:
        raw = data.pop("phone")
        tutor.user.phone = normalise_phone(raw) if raw else None

    # Relationships are replaced wholesale; scalars are patched.
    subjects = data.pop("subjects", None)
    areas = data.pop("areas", None)

    for field, value in data.items():
        setattr(tutor, field, value)

    if subjects is not None:
        tutor.subjects = get_or_create_subjects(db, subjects)
    if areas is not None:
        # One query for the whole list, not one per area.
        tutor.areas = get_or_create_areas(db, areas)

    db.commit()
    db.refresh(tutor)
    return _tutor_out(tutor)


@router.get("/guardian", response_model=GuardianProfileOut)
def get_guardian_profile(guardian: CurrentGuardian):
    return GuardianProfileOut(
        user_id=guardian.user_id,
        full_name=guardian.user.full_name,
        phone=guardian.user.phone,
        email=guardian.user.email,
        area=guardian.area.name if guardian.area else None,
        default_address=guardian.default_address,
        preferred_language=guardian.preferred_language,
    )


@router.put("/guardian", response_model=GuardianProfileOut)
def update_guardian_profile(
    body: GuardianProfileIn, db: DbSession, guardian: CurrentGuardian
):
    data = body.model_dump(exclude_unset=True)

    # These live on the user row, not the profile.
    if "full_name" in data:
        guardian.user.full_name = data.pop("full_name")
    if "email" in data:
        guardian.user.email = data.pop("email")
    if "phone" in data:
        raw = data.pop("phone")
        guardian.user.phone = normalise_phone(raw) if raw else None

    area = data.pop("area", None)
    for field, value in data.items():
        setattr(guardian, field, value)
    if area:
        guardian.area = get_or_create_area(db, area)

    db.commit()
    db.refresh(guardian)
    return get_guardian_profile(guardian)
