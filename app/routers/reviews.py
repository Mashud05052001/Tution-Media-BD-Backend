"""Guardians rating the tutor they hired.

One rating per tuition, written by the guardian who posted it, and only once
a bid on it has been accepted. That last rule is the whole point: on a board
this small a rating from someone who never actually studied with the tutor is
worth less than no rating at all, and "accepted" is the only moment the two
of them are known to have worked together.

`tutor_profiles.rating` and `review_count` are the rolled-up form of this
table. They are recomputed here on every write rather than aggregated on
read, because a board of thirty bids reads them thirty times and writes them
almost never.
"""

from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.orm import joinedload

from app.deps import CurrentGuardian, CurrentTutor, DbSession
from app.models import (
    Bid,
    BidStatus,
    GuardianProfile,
    Notification,
    NotificationKind,
    Review,
    TuitionPost,
    TutorProfile,
)
from app.schemas import ReviewIn, ReviewOut

router = APIRouter(tags=["reviews"])


def _recompute(db: DbSession, tutor_id: int) -> None:
    """Roll this tutor's reviews up onto their profile.

    Rounded to one decimal because that is how it is rendered — storing more
    precision than the UI shows invites two surfaces disagreeing about what
    4.25 is.
    """
    average, count = db.execute(
        select(func.avg(Review.rating), func.count(Review.id)).where(
            Review.tutor_id == tutor_id
        )
    ).one()

    profile = db.get(TutorProfile, tutor_id)
    if profile is None:
        return
    profile.rating = round(float(average), 1) if count else None
    profile.review_count = count or 0


def _out(review: Review, guardian_name: str | None = None) -> ReviewOut:
    out = ReviewOut.model_validate(review)
    out.guardian_name = guardian_name
    return out


def _accepted_tutor_id(db: DbSession, post: TuitionPost) -> int:
    """The tutor who was hired for this post, or 409 if nobody was."""
    tutor_id = db.scalar(
        select(Bid.tutor_id).where(
            Bid.post_id == post.id, Bid.status == BidStatus.accepted
        )
    )
    if tutor_id is None:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "You can rate a tutor once you have accepted their bid",
        )
    return tutor_id


@router.put("/tuitions/{post_id}/review", response_model=ReviewOut)
def rate_tutor(
    post_id: int, body: ReviewIn, db: DbSession, guardian: CurrentGuardian
):
    """Rate the tutor hired for this tuition, or change an existing rating.

    PUT rather than POST: there is at most one review per tuition, writing it
    twice is an edit rather than a second review, and the unique constraint
    says so too. That also makes a retried request harmless.
    """
    post = db.scalar(
        select(TuitionPost)
        .options(joinedload(TuitionPost.area))
        .where(TuitionPost.id == post_id)
    )
    if post is None or post.guardian_id != guardian.user_id:
        # 404 rather than 403, as elsewhere: nobody learns that someone else's
        # post exists at this id.
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such tuition")

    tutor_id = _accepted_tutor_id(db, post)

    review = db.scalar(
        select(Review).where(
            Review.post_id == post_id, Review.guardian_id == guardian.user_id
        )
    )
    if review is None:
        review = Review(
            post_id=post_id,
            tutor_id=tutor_id,
            guardian_id=guardian.user_id,
            rating=body.rating,
            comment=body.comment,
        )
        db.add(review)
        db.add(
            Notification(
                user_id=tutor_id,
                title=f"You were rated {body.rating} out of 5",
                meta=f"{post.area.name} · {post.code}",
                post_id=post.id,
                kind=NotificationKind.review,
            )
        )
    else:
        review.rating = body.rating
        review.comment = body.comment
        review.updated_at = datetime.now(timezone.utc)
        # No second notification on an edit: the tutor has already been told,
        # and a rating nudged from 4 to 5 is not worth a bell of its own.

    db.flush()
    _recompute(db, tutor_id)
    db.commit()
    db.refresh(review)
    return _out(review, guardian.user.full_name)


@router.get("/tuitions/{post_id}/review", response_model=ReviewOut | None)
def my_review(post_id: int, db: DbSession, guardian: CurrentGuardian):
    """This guardian's rating of this tuition, or null if they have not left one.

    Null rather than 404: "not rated yet" is the ordinary case the form opens
    in, not an error worth a red state on the client.
    """
    post = db.scalar(select(TuitionPost).where(TuitionPost.id == post_id))
    if post is None or post.guardian_id != guardian.user_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such tuition")

    review = db.scalar(
        select(Review).where(
            Review.post_id == post_id, Review.guardian_id == guardian.user_id
        )
    )
    return _out(review, guardian.user.full_name) if review else None


@router.get("/profiles/tutor/reviews", response_model=list[ReviewOut])
def reviews_about_me(db: DbSession, tutor: CurrentTutor):
    """What guardians have said about the signed-in tutor, newest first."""
    rows = db.execute(
        select(Review, GuardianProfile)
        .join(GuardianProfile, GuardianProfile.user_id == Review.guardian_id)
        .options(joinedload(GuardianProfile.user))
        .where(Review.tutor_id == tutor.user_id)
        .order_by(Review.created_at.desc())
    ).all()
    return [_out(review, gp.user.full_name) for review, gp in rows]
