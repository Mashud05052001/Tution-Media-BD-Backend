"""What happened since you last looked.

This exists because accepting a bid used to be a dead end: the status changed,
a notification went out, and neither person had a screen that told them what
they were now supposed to do. An engagement is that screen's content — the
agreed arrangement, the other party's number, and the thread they can talk in.

Everything here is derived; nothing in this module writes.
"""

from __future__ import annotations

from fastapi import APIRouter
from sqlalchemy import func, select
from sqlalchemy.orm import joinedload

from app.deps import CurrentUser, DbSession
from app.models import (
    Bid,
    BidStatus,
    Conversation,
    GuardianProfile,
    Message,
    Review,
    Role,
    Student,
    TuitionPost,
    TutorProfile,
)
from app.schemas import EngagementOut, PartyOut, StudentOut, UpdatesOut
from app.services import post_title, serialise_threads, thread_load_options

router = APIRouter(prefix="/updates", tags=["updates"])


def _students(post: TuitionPost) -> list[StudentOut]:
    return [
        StudentOut(
            id=s.id,
            class_label=s.class_label,
            curriculum=s.curriculum,
            medium=s.medium,
            gender=s.gender,
            subjects=sorted(sub.name for sub in s.subjects),
        )
        for s in post.students
    ]


@router.get("", response_model=UpdatesOut)
def my_updates(db: DbSession, user: CurrentUser, threads: bool = True):
    """Accepted arrangements and live threads, for either role.

    A constant number of queries whatever the volume. `threads=false` skips
    the thread list: the app's screens read only the engagements (the chat
    page fetches its own threads), and the list was five of this endpoint's
    twelve round trips — about two seconds from the deployed API. Defaults to
    on, so the response is unchanged for anything else that calls it.
    """
    is_tutor = user.role is Role.tutor

    # An accepted bid is the only bid state that means something is *on*, so
    # it is the only one that becomes an engagement. Shortlists and declines
    # stay in the activity feed, which the bell already carries.
    seat = (
        Bid.tutor_id == user.id
        if is_tutor
        else TuitionPost.guardian_id == user.id
    )
    stmt = (
        select(Bid)
        .join(TuitionPost, TuitionPost.id == Bid.post_id)
        .options(
            joinedload(Bid.post).joinedload(TuitionPost.area),
            joinedload(Bid.post)
            .joinedload(TuitionPost.students)
            .joinedload(Student.subjects),
            joinedload(Bid.post)
            .joinedload(TuitionPost.guardian)
            .joinedload(GuardianProfile.user),
            joinedload(Bid.tutor).joinedload(TutorProfile.user),
        )
        .where(seat, Bid.status == BidStatus.accepted)
        # Newest arrangement first. `decided_at` is null on rows accepted
        # before it was recorded, so those fall back to when the bid was made.
        .order_by(func.coalesce(Bid.decided_at, Bid.created_at).desc())
    )
    bids = db.scalars(stmt).unique().all()

    # The thread that goes with each engagement. Accepting opens one, so this
    # is a lookup rather than a guess — but it stays a left join in spirit,
    # since an arrangement accepted before threads existed has none.
    threads_by_pair: dict[tuple[int, int], Conversation] = {}
    if bids:
        rows = db.scalars(
            select(Conversation).where(
                Conversation.post_id.in_([b.post_id for b in bids])
            )
        ).all()
        threads_by_pair = {(c.post_id, c.tutor_id): c for c in rows}

    thread_ids = [c.id for c in threads_by_pair.values()]
    unread: dict[int, int] = {}
    if thread_ids:
        unread = {
            thread_id: n
            for thread_id, n in db.execute(
                select(Message.conversation_id, func.count(Message.id))
                .where(
                    Message.conversation_id.in_(thread_ids),
                    Message.sender_id != user.id,
                    Message.read_at.is_(None),
                )
                .group_by(Message.conversation_id)
            ).all()
        }

    # One query for every rating on this page, keyed by post. A review belongs
    # to the post, so the same lookup serves both seats: the guardian who wrote
    # it and the tutor it is about.
    reviews_by_post: dict[int, Review] = {}
    if bids:
        reviews_by_post = {
            r.post_id: r
            for r in db.scalars(
                select(Review).where(Review.post_id.in_([b.post_id for b in bids]))
            ).all()
        }

    engagements: list[EngagementOut] = []
    for bid in bids:
        post = bid.post
        review = reviews_by_post.get(post.id)
        # Both sides of a settled arrangement get the other's number — that is
        # what "accepted" buys. Before acceptance neither sees anything, which
        # the bid endpoints already enforce.
        if is_tutor:
            other = PartyOut(
                id=post.guardian_id,
                name=post.guardian.user.full_name,
                role=Role.guardian,
                subtitle=post.area.name,
                phone=post.contact_phone or post.guardian.user.phone,
            )
        else:
            other = PartyOut(
                id=bid.tutor_id,
                name=bid.tutor.user.full_name,
                role=Role.tutor,
                subtitle=bid.tutor.institution,
                phone=bid.tutor.user.phone,
            )

        thread = threads_by_pair.get((post.id, bid.tutor_id))
        engagements.append(
            EngagementOut(
                bid_id=bid.id,
                post_id=post.id,
                post_code=post.code,
                post_title=post_title(post),
                area=post.area.name,
                address=post.address,
                students=_students(post),
                days=post.days,
                duration_hours=float(post.duration_hours),
                time_of_day=post.time_of_day,
                amount=bid.amount,
                budget=post.budget,
                decided_at=bid.decided_at,
                other=other,
                thread_id=thread.id if thread else None,
                unread=unread.get(thread.id, 0) if thread else 0,
                my_rating=review.rating if review else None,
                my_rating_comment=review.comment if review else None,
            )
        )

    if not threads:
        return UpdatesOut(engagements=engagements, threads=[], unread_messages=0)

    side = (
        Conversation.tutor_id == user.id
        if is_tutor
        else Conversation.guardian_id == user.id
    )
    conversations = (
        db.scalars(
            select(Conversation)
            .options(*thread_load_options())
            .where(side)
            .order_by(
                func.coalesce(
                    Conversation.last_message_at, Conversation.created_at
                ).desc()
            )
        )
        .unique()
        .all()
    )
    thread_list = serialise_threads(db, conversations, user)

    return UpdatesOut(
        engagements=engagements,
        threads=thread_list,
        unread_messages=sum(t.unread for t in thread_list),
    )
