"""Direct messages between a guardian and a tutor, about one post.

Who may start a thread is the only interesting rule here, and it exists to
keep the board from becoming an inbox. It is the same rule for both sides:

* there must be a bid between the two on that post, and
* the guardian must have **shortlisted or accepted** it.

Shortlisting is therefore the act that opens the channel. A guardian used to
be able to message any bidder, which on a post with thirty bids made the
shortlist meaningless and turned the first reply into the real filter. Now
the decision comes first and the conversation follows it, which is also why
`_decide` opens the thread itself the moment a bid is shortlisted or
accepted — by the time either side presses "message", the room already
exists.

Either way the thread is the same row, so the two sides never end up talking
past each other in separate threads.
"""

from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException, status
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import joinedload

from app.deps import CurrentUser, DbSession
from app.models import (
    Bid,
    BidStatus,
    Conversation,
    Message,
    Notification,
    NotificationKind,
    Role,
    TuitionPost,
)
from app.schemas import (
    MessageCreate,
    MessageOut,
    ThreadOpen,
    ThreadOut,
    UnreadCount,
)
from app.services import post_title, serialise_threads, thread_load_options

router = APIRouter(prefix="/chat", tags=["chat"])

# A thread is a conversation, not an archive. Enough to scroll back through a
# negotiation, not enough to make the first paint wait on a year of history.
PAGE = 200


def _preview(body: str, limit: int = 80) -> str:
    """A message squeezed into a notification line."""
    clean = " ".join(body.split())
    return clean if len(clean) <= limit else clean[: limit - 1].rstrip() + "…"


def _load_thread(db: DbSession, thread_id: int, user: CurrentUser) -> Conversation:
    """Fetch a thread the caller is actually in.

    404 rather than 403 for an outsider, for the same reason the bid endpoints
    do it: nobody should learn that a thread exists at this id.
    """
    thread = (
        db.scalars(
            select(Conversation)
            .options(*thread_load_options())
            .where(Conversation.id == thread_id)
        )
        .unique()
        .first()
    )
    if thread is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such conversation")
    if user.id not in (thread.guardian_id, thread.tutor_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such conversation")
    return thread


def open_thread(db, post: TuitionPost, tutor_id: int) -> Conversation:
    """The thread for this tutor on this post, creating it if it is the first.

    Shared with the bids router, which calls it the moment a bid is accepted,
    so the two of them have somewhere to talk without either having to press
    anything first.
    """
    existing = db.scalar(
        select(Conversation).where(
            Conversation.post_id == post.id, Conversation.tutor_id == tutor_id
        )
    )
    if existing is not None:
        return existing

    thread = Conversation(
        post_id=post.id, guardian_id=post.guardian_id, tutor_id=tutor_id
    )
    db.add(thread)
    db.flush()
    return thread


@router.get("/threads", response_model=list[ThreadOut])
def my_threads(db: DbSession, user: CurrentUser):
    """Every thread this person is in, most recently active first.

    An empty thread — opened by an accept, never written in — sorts by when it
    was created, so a fresh hire appears at the top rather than at the bottom.
    """
    side = (
        Conversation.tutor_id == user.id
        if user.role is Role.tutor
        else Conversation.guardian_id == user.id
    )
    stmt = (
        select(Conversation)
        .options(*thread_load_options())
        .where(side)
        .order_by(
            func.coalesce(Conversation.last_message_at, Conversation.created_at).desc()
        )
    )
    threads = db.scalars(stmt).unique().all()
    return serialise_threads(db, threads, user)


@router.post("/threads", response_model=ThreadOut, status_code=status.HTTP_201_CREATED)
def start_thread(body: ThreadOpen, db: DbSession, user: CurrentUser):
    post = db.scalar(
        select(TuitionPost)
        .options(joinedload(TuitionPost.area))
        .where(TuitionPost.id == body.post_id)
    )
    if post is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such tuition")

    if user.role is Role.tutor:
        tutor_id = user.id
    else:
        if post.guardian_id != user.id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "No such tuition")
        if body.tutor_id is None:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY, "Which tutor do you mean?"
            )
        tutor_id = body.tutor_id

    bid = db.scalar(
        select(Bid).where(Bid.post_id == post.id, Bid.tutor_id == tutor_id)
    )
    if bid is None:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "There is no bid between you on this tuition yet",
        )
    if bid.status not in (BidStatus.shortlisted, BidStatus.accepted):
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "Shortlist this tutor first — that is what opens the conversation"
            if user.role is Role.guardian
            else "You can message this guardian once they shortlist or accept your bid",
        )

    try:
        thread = open_thread(db, post, tutor_id)
        db.commit()
    except IntegrityError:
        # Both sides pressed "message" at once; the unique constraint settled
        # it, so take whichever row won.
        db.rollback()
        thread = db.scalar(
            select(Conversation).where(
                Conversation.post_id == post.id, Conversation.tutor_id == tutor_id
            )
        )
        if thread is None:
            raise

    # Re-read through the loader so the response carries the post, area,
    # students and both users without a query per field.
    return serialise_threads(db, [_load_thread(db, thread.id, user)], user)[0]


@router.get("/threads/{thread_id}", response_model=ThreadOut)
def one_thread(thread_id: int, db: DbSession, user: CurrentUser):
    thread = _load_thread(db, thread_id, user)
    return serialise_threads(db, [thread], user)[0]


@router.get("/threads/{thread_id}/messages", response_model=list[MessageOut])
def thread_messages(thread_id: int, db: DbSession, user: CurrentUser):
    """The thread, oldest first — and reading it marks it read.

    Marking happens here rather than on a separate call because opening a
    conversation *is* reading it, and a second round trip to say so would be
    one the phone pays for on every poll.
    """
    thread = _load_thread(db, thread_id, user)

    marked = db.execute(
        update(Message)
        .where(
            Message.conversation_id == thread.id,
            Message.sender_id != user.id,
            Message.read_at.is_(None),
        )
        .values(read_at=datetime.now(timezone.utc))
    )
    if marked.rowcount:
        db.commit()

    stmt = (
        select(Message)
        .where(Message.conversation_id == thread.id)
        .order_by(Message.created_at.desc())
        .limit(PAGE)
    )
    newest_first = list(db.scalars(stmt))
    return newest_first[::-1]


@router.post(
    "/threads/{thread_id}/messages",
    response_model=MessageOut,
    status_code=status.HTTP_201_CREATED,
)
def send_message(thread_id: int, body: MessageCreate, db: DbSession, user: CurrentUser):
    thread = _load_thread(db, thread_id, user)

    text = body.body.strip()
    if not text:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Write something first")

    message = Message(conversation_id=thread.id, sender_id=user.id, body=text)
    db.add(message)
    thread.last_message_at = datetime.now(timezone.utc)

    recipient = thread.guardian_id if user.id == thread.tutor_id else thread.tutor_id
    db.add(
        Notification(
            user_id=recipient,
            title=f"{user.full_name}: {_preview(text)}",
            meta=f"{post_title(thread.post)} · {thread.post.code}",
            post_id=thread.post_id,
            kind=NotificationKind.message,
            thread_id=thread.id,
        )
    )

    db.commit()
    db.refresh(message)
    return message


@router.get("/unread", response_model=UnreadCount)
def unread_messages(db: DbSession, user: CurrentUser):
    """One number for the badge on the Messages tab."""
    side = (
        Conversation.tutor_id == user.id
        if user.role is Role.tutor
        else Conversation.guardian_id == user.id
    )
    total = db.scalar(
        select(func.count(Message.id))
        .join(Conversation, Conversation.id == Message.conversation_id)
        .where(side, Message.sender_id != user.id, Message.read_at.is_(None))
    )
    return UnreadCount(unread=total or 0)
