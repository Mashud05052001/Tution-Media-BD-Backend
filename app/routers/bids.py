"""Placing bids, and the guardian's accept / shortlist / decline decisions."""

from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import selectinload

from app.config import get_settings
from app.deps import CurrentGuardian, CurrentTutor, DbSession
from app.models import (
    Bid,
    BidStatus,
    GenderPref,
    Notification,
    NotificationKind,
    PostStatus,
    TuitionPost,
    TutorProfile,
    User,
)
from app.routers.chat import open_thread
from app.schemas import (
    BidCreate,
    BidOut,
    BidWithTutor,
    TuitionPublic,
    TuitionWithContact,
    TutorSummary,
)
from app.services import post_load_options, serialise_posts

router = APIRouter(tags=["bids"])

settings = get_settings()


def _summary(tutor: TutorProfile, *, hired: bool = False) -> TutorSummary:
    """The tutor as a guardian sees them on a bid.

    `hired` is what releases the phone number, and it is passed per bid rather
    than read off the tutor, because the same tutor can be hired on one of a
    guardian's posts and still only a bidder on another.
    """
    return TutorSummary(
        id=tutor.user_id,
        name=tutor.user.full_name,
        institution=tutor.institution,
        experience_years=tutor.experience_years,
        rating=float(tutor.rating) if tutor.rating is not None else None,
        review_count=tutor.review_count,
        # A tutor counts as verified once an ID document has been approved.
        verified=any(d.status.value == "verified" for d in tutor.user.documents),
        subjects=sorted(s.name for s in tutor.subjects),
        phone=tutor.user.phone if hired else None,
    )


@router.post(
    "/tuitions/{post_id}/bids",
    response_model=BidOut,
    status_code=status.HTTP_201_CREATED,
)
def place_bid(post_id: int, body: BidCreate, db: DbSession, tutor: CurrentTutor):
    post = db.get(TuitionPost, post_id)
    if post is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such tuition")
    if post.status is PostStatus.filled:
        raise HTTPException(status.HTTP_409_CONFLICT, "This tuition has been filled")

    # The board already hides these, so reaching this is either an old tab, a
    # shared link, or someone calling the API directly. Enforced here because
    # the board is presentation and this is the rule.
    if post.gender_pref is not GenderPref.any:
        if tutor.gender is None:
            raise HTTPException(
                status.HTTP_403_FORBIDDEN,
                "This guardian asked for a "
                f"{post.gender_pref.value} tutor. Add your gender to your "
                "teaching profile to bid on posts like this one.",
            )
        if tutor.gender is not post.gender_pref:
            raise HTTPException(
                status.HTTP_403_FORBIDDEN,
                f"This guardian asked for a {post.gender_pref.value} tutor.",
            )

    existing = db.scalar(
        select(Bid).where(Bid.post_id == post_id, Bid.tutor_id == tutor.user_id)
    )
    if existing is not None:
        # Re-bidding updates rather than duplicating — the unique constraint
        # on (post_id, tutor_id) would reject a second row anyway.
        if existing.status is BidStatus.accepted:
            raise HTTPException(status.HTTP_409_CONFLICT, "Your bid was already accepted")

        # The first bid on a post is free. Bidding again *after a decline* is
        # the chargeable one — editing a bid nobody has ruled on yet is the
        # tutor adjusting their own offer, and charging for that would put a
        # price on fixing a typo.
        chargeable = existing.status is BidStatus.declined
        if chargeable and existing.rebid_paid_at is None:
            raise HTTPException(
                status.HTTP_402_PAYMENT_REQUIRED,
                f"This guardian declined your bid. Bidding again on it costs "
                f"৳{settings.rebid_fee}.",
            )

        previous_amount = existing.amount
        existing.amount = body.amount
        existing.message = body.message
        if chargeable:
            # Back in the running. The previous decision no longer describes
            # this row; leaving it set would put a bid that is waiting again
            # under "turned down" on the tutor's own list.
            existing.status = BidStatus.pending
            existing.decided_at = None
        # Otherwise the status stands. Editing used to reset every bid to
        # pending, so a shortlisted tutor who adjusted their price was quietly
        # un-shortlisted — dropped back to undecided, cut off from the chat
        # the shortlist had opened, and the guardian was never told.
        if existing.status is BidStatus.shortlisted and body.amount != previous_amount:
            # The guardian is weighing this offer, so a new number on it is
            # worth telling them about.
            db.add(
                Notification(
                    user_id=post.guardian_id,
                    title=f"{tutor.user.full_name} changed their bid to ৳{body.amount:,}",
                    meta=f"{post.area.name} · {post.code}",
                    post_id=post.id,
                    kind=NotificationKind.bid_placed,
                )
            )
        if chargeable:
            # Spend the unlock rather than leaving it set, so paying twice in
            # a row cannot bank a spare attempt.
            existing.rebid_paid_at = None
            existing.attempts += 1
            # The guardian ruled on this once already; a second offer from the
            # same tutor is news rather than noise, and they are the only
            # person who can act on it.
            db.add(
                Notification(
                    user_id=post.guardian_id,
                    title=f"{tutor.user.full_name} has bid again, ৳{body.amount:,}",
                    meta=f"{post.area.name} · {post.code}",
                    post_id=post.id,
                    kind=NotificationKind.bid_placed,
                )
            )
        db.commit()
        db.refresh(existing)
        return existing

    bid = Bid(
        post_id=post_id,
        tutor_id=tutor.user_id,
        amount=body.amount,
        message=body.message,
    )
    db.add(bid)
    db.add(
        Notification(
            user_id=post.guardian_id,
            title=f"{tutor.user.full_name} bid ৳{body.amount:,} on your post",
            meta=f"{post.area.name} · {post.code}",
            post_id=post.id,
            kind=NotificationKind.bid_placed,
        )
    )
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "You have already bid on this tuition")

    db.refresh(bid)
    return bid


@router.post("/tuitions/{post_id}/rebid-unlock", response_model=BidOut)
def unlock_rebid(post_id: int, db: DbSession, tutor: CurrentTutor):
    """Buy one more bid on a tuition that turned this tutor down.

    **There is no payment gateway behind this yet, deliberately.** What this
    commit settles is the rule, the counter and the shape of the hole a charge
    drops into; wiring bKash or SSLCommerz means taking their callback,
    verifying it, and then doing exactly what this function already does.
    Nothing above it changes when that happens.

    Until then it unlocks without charging, so the whole flow can be used and
    tested end to end rather than sitting behind a half-built checkout. It
    writes a timestamp rather than a flag so a real payment has something to
    reconcile against, and `place_bid` clears it on use so one unlock buys
    exactly one bid.
    """
    post = db.get(TuitionPost, post_id)
    if post is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such tuition")
    if post.status is PostStatus.filled:
        raise HTTPException(status.HTTP_409_CONFLICT, "This tuition has been filled")

    bid = db.scalar(
        select(Bid).where(Bid.post_id == post_id, Bid.tutor_id == tutor.user_id)
    )
    if bid is None:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND, "You have not bid on this tuition"
        )
    if bid.status is not BidStatus.declined:
        # Nothing to unlock: a pending bid can already be edited for free and
        # an accepted one is not up for revision.
        raise HTTPException(
            status.HTTP_409_CONFLICT, "This bid does not need unlocking"
        )
    if bid.rebid_paid_at is None:
        bid.rebid_paid_at = datetime.now(timezone.utc)
        db.commit()
        db.refresh(bid)
    # Already unlocked and unspent: returning it rather than refusing keeps a
    # double-tap from costing a second fee once one is actually charged.
    return bid


@router.get("/bids/mine", response_model=list[BidOut])
def my_bids(db: DbSession, tutor: CurrentTutor):
    stmt = (
        select(Bid)
        .where(Bid.tutor_id == tutor.user_id)
        .order_by(Bid.created_at.desc())
    )
    return list(db.scalars(stmt))


# The union, not TuitionPublic alone: a tutor whose bid was accepted has
# earned the guardian's number, and declaring the narrower model here threw it
# away on the way out — the My Bids page had a contact line it could never
# show. `serialise_post` still decides per post who has earned what.
@router.get("/bids/mine/posts", response_model=list[TuitionWithContact | TuitionPublic])
def my_bid_posts(db: DbSession, tutor: CurrentTutor):
    """The tuitions this tutor has bid on, newest bid first.

    Each post already carries the viewer's own bid in `my_bid`, so this one
    response holds everything the My Bids page renders. It previously built that
    view client-side: `/bids/mine`, then a separate `/tuitions/{id}` per bid.
    Twenty bids meant twenty-one requests, each with its own round trips and
    each counting against the rate limit.

    Filled posts are included deliberately — a tutor whose bid was accepted
    still needs to see it, and this is not the public board.
    """
    stmt = (
        select(TuitionPost)
        .options(*post_load_options())
        .join(Bid, Bid.post_id == TuitionPost.id)
        .where(Bid.tutor_id == tutor.user_id)
        .order_by(Bid.created_at.desc())
    )
    posts = db.scalars(stmt).unique().all()
    return serialise_posts(db, posts, tutor.user)


@router.delete("/bids/{bid_id}", status_code=status.HTTP_204_NO_CONTENT)
def withdraw_bid(bid_id: int, db: DbSession, tutor: CurrentTutor):
    bid = db.get(Bid, bid_id)
    if bid is None or bid.tutor_id != tutor.user_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such bid")
    if bid.status is BidStatus.accepted:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "An accepted bid cannot be withdrawn — contact the guardian",
        )
    if bid.status is BidStatus.declined:
        # Already out of the running, so there is nothing to withdraw. Allowing
        # it was also a way round the rebid fee: delete the declined row, and
        # the next bid was a fresh first bid, free.
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "This bid was declined, so there is nothing to withdraw",
        )

    post = db.get(TuitionPost, bid.post_id)
    was_shortlisted = bid.status is BidStatus.shortlisted
    db.delete(bid)
    db.flush()
    # Same rule as a decline: a post reads "Reviewing bids" only while
    # someone is still shortlisted on it.
    if was_shortlisted and post is not None and post.status is PostStatus.reviewing:
        still_reviewing = db.scalar(
            select(Bid.id).where(
                Bid.post_id == post.id, Bid.status == BidStatus.shortlisted
            )
        )
        if still_reviewing is None:
            post.status = PostStatus.open
    db.commit()


@router.get("/tuitions/{post_id}/bids", response_model=list[BidWithTutor])
def bids_for_post(post_id: int, db: DbSession, guardian: CurrentGuardian):
    post = db.get(TuitionPost, post_id)
    if post is None or post.guardian_id != guardian.user_id:
        # Not "forbidden" — a guardian should not learn that someone else's
        # post exists at this id.
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such tuition")

    stmt = (
        select(Bid)
        .where(Bid.post_id == post_id)
        .options(
            # `documents` is loaded too: _summary derives `verified` from it,
            # so stopping at `user` left one query per bid on the page.
            selectinload(Bid.tutor)
            .selectinload(TutorProfile.user)
            .selectinload(User.documents),
            selectinload(Bid.tutor).selectinload(TutorProfile.subjects),
        )
        .order_by(Bid.created_at.desc())
    )
    return [
        BidWithTutor(
            id=b.id,
            amount=b.amount,
            message=b.message,
            status=b.status,
            created_at=b.created_at,
            tutor=_summary(b.tutor, hired=b.status is BidStatus.accepted),
        )
        for b in db.scalars(stmt).unique()
    ]


def _decide(db: DbSession, bid_id: int, guardian_id: int, to: BidStatus) -> Bid:
    bid = db.get(Bid, bid_id)
    if bid is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such bid")

    post = db.get(TuitionPost, bid.post_id)
    if post is None or post.guardian_id != guardian_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such bid")

    # Deciding the same way twice is a no-op rather than a second
    # notification. The buttons disable themselves, so reaching this means a
    # double click, a stale tab, or a retry — none of which should tell the
    # tutor they have been shortlisted all over again.
    if bid.status is to:
        return bid

    # An accepted bid is not a bid any more: the arrangement, the thread and
    # the exchanged phone numbers all hang off it, and none of them unwind by
    # flipping a status. Changing one is a conversation, not a button.
    if bid.status is BidStatus.accepted:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "You have hired this tutor. Message them to change the arrangement.",
        )

    # Someone else has already been hired. Shortlisting another bid here used
    # to set the post back to `reviewing` — un-filling a filled post, putting
    # it back on the board, and leaving the accepted bid accepted on a tuition
    # that now looked open.
    if post.status is PostStatus.filled:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "You have already hired a tutor for this tuition",
        )

    bid.status = to
    bid.decided_at = datetime.now(timezone.utc)

    if to is BidStatus.accepted:
        post.status = PostStatus.filled
        # Everyone else is out. The partial unique index would reject a second
        # accepted bid anyway, but this keeps the other rows honest.
        for other in post.bids:
            if other.id != bid.id and other.status is not BidStatus.declined:
                other.status = BidStatus.declined
                other.decided_at = bid.decided_at
                db.add(
                    Notification(
                        user_id=other.tutor_id,
                        title="Another tutor was chosen for this tuition",
                        meta=f"{post.area.name} · {post.code}",
                        post_id=post.id,
                        kind=NotificationKind.bid_declined,
                    )
                )
        title = "Your bid was accepted — contact details are now visible"
        kind = NotificationKind.bid_accepted
    elif to is BidStatus.shortlisted:
        post.status = PostStatus.reviewing
        title = "You have been shortlisted"
        kind = NotificationKind.bid_shortlisted
    else:
        title = "Your bid was not selected this time"
        kind = NotificationKind.bid_declined
        # Back to plain `open` once nothing is under consideration any more.
        # Without this a guardian who shortlisted someone and then turned them
        # down left the post reading "Reviewing bids" with nothing being
        # reviewed.
        still_reviewing = any(
            other.id != bid.id and other.status is BidStatus.shortlisted
            for other in post.bids
        )
        if post.status is PostStatus.reviewing and not still_reviewing:
            post.status = PostStatus.open

    thread = None
    if to in (BidStatus.accepted, BidStatus.shortlisted):
        # The decision is the invitation to talk, so the thread is opened here
        # rather than waiting for one of them to press something. Both sides
        # then find it already in their Messages list.
        thread = open_thread(db, post, bid.tutor_id)

    db.add(
        Notification(
            user_id=bid.tutor_id,
            title=title,
            meta=f"{post.area.name} · {post.code}",
            post_id=post.id,
            kind=kind,
            thread_id=thread.id if thread else None,
        )
    )

    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "Another tutor has already been accepted for this tuition",
        )

    db.refresh(bid)
    return bid


@router.post("/bids/{bid_id}/accept", response_model=BidOut)
def accept_bid(bid_id: int, db: DbSession, guardian: CurrentGuardian):
    return _decide(db, bid_id, guardian.user_id, BidStatus.accepted)


@router.post("/bids/{bid_id}/shortlist", response_model=BidOut)
def shortlist_bid(bid_id: int, db: DbSession, guardian: CurrentGuardian):
    return _decide(db, bid_id, guardian.user_id, BidStatus.shortlisted)


@router.post("/bids/{bid_id}/decline", response_model=BidOut)
def decline_bid(bid_id: int, db: DbSession, guardian: CurrentGuardian):
    return _decide(db, bid_id, guardian.user_id, BidStatus.declined)
