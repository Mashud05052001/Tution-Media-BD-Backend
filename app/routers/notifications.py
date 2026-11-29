"""The bell in the top bar.

Rows are written by the bid endpoints — a guardian hears about every new bid,
a tutor about every decision on theirs. Nothing here creates them.
"""

from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException, status
from sqlalchemy import select, update

from app.deps import CurrentUser, DbSession
from app.models import Notification
from app.schemas import NotificationOut, UnreadCount

router = APIRouter(prefix="/notifications", tags=["notifications"])

# A bell menu shows a handful; nobody scrolls a year of history in a dropdown.
PAGE = 30


@router.get("", response_model=list[NotificationOut])
def my_notifications(db: DbSession, user: CurrentUser, unread_only: bool = False):
    query = select(Notification).where(Notification.user_id == user.id)
    if unread_only:
        query = query.where(Notification.read_at.is_(None))
    query = query.order_by(Notification.created_at.desc()).limit(PAGE)
    return list(db.scalars(query))


@router.post("/read", response_model=UnreadCount)
def mark_all_read(db: DbSession, user: CurrentUser):
    db.execute(
        update(Notification)
        .where(Notification.user_id == user.id, Notification.read_at.is_(None))
        .values(read_at=datetime.now(timezone.utc))
    )
    db.commit()
    return UnreadCount(unread=0)


@router.post("/{notification_id}/read", response_model=NotificationOut)
def mark_one_read(notification_id: int, db: DbSession, user: CurrentUser):
    note = db.get(Notification, notification_id)
    if note is None or note.user_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such notification")
    if note.read_at is None:
        note.read_at = datetime.now(timezone.utc)
        db.commit()
        db.refresh(note)
    return note
