"""A notification kind for ratings

"You were rated 4 out of 5" was written with no kind, so the client could
not tell it apart from a bare post notice and sent the tutor to the bid
sheet for that post — a post they were already hired on, showing an "Update
bid" form that would only answer 409. With a kind of its own it leads to
the arrangement on My Bids instead.

The value is added in an autocommit block: Postgres refuses to use an enum
value inside the transaction that created it, and the backfill below needs
to. Rows written before this have no kind, so they are matched on the one
title the reviews router has ever used.

Revision ID: c8a1f3d27b54
Revises: b7d2e9f41a06
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "c8a1f3d27b54"
down_revision: str | Sequence[str] | None = "b7d2e9f41a06"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute("ALTER TYPE notification_kind ADD VALUE IF NOT EXISTS 'review'")
    op.execute(
        "UPDATE notifications SET kind = 'review' "
        "WHERE kind IS NULL AND title LIKE 'You were rated % out of 5'"
    )


def downgrade() -> None:
    op.execute("UPDATE notifications SET kind = NULL WHERE kind = 'review'")
    op.execute("ALTER TYPE notification_kind RENAME TO notification_kind_old")
    op.execute(
        "CREATE TYPE notification_kind AS ENUM "
        "('bid_placed', 'bid_shortlisted', 'bid_accepted', 'bid_declined', 'message')"
    )
    op.execute(
        "ALTER TABLE notifications ALTER COLUMN kind TYPE notification_kind "
        "USING kind::text::notification_kind"
    )
    op.execute("DROP TYPE notification_kind_old")
