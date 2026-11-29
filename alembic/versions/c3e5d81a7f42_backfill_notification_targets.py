"""give the old notifications somewhere to go

When `post_id` arrived, the migration that added it chose to leave existing
rows null, on the grounds that recovering the id meant "parsing a display
string". That was the wrong call, and the result was a bell full of rows that
look clickable and are not — every notification written before today.

The string is not really a display string. `meta` is built as
"{area} · {code}", and the code is `tuition_posts.code`: unique, indexed, and
four digits behind a fixed `TB-` prefix. Matching on it is a join on a business
key, not a guess. Rows whose post has since been deleted simply match nothing
and stay null, which is the same outcome as before for them.

`kind` is recovered from the title, which is a closed set — these are the exact
strings the API wrote, and a backfill reads the past rather than constraining
the future. A row that matches none of them keeps a null kind and falls back to
its post, which is now set.

Revision ID: c3e5d81a7f42
Revises: b1c7f4a92d30
Create Date: 2026-10-01

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'c3e5d81a7f42'
down_revision: Union[str, None] = 'b1c7f4a92d30'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# title pattern -> the kind it was. Ordered, first match wins.
KINDS = [
    ("Your bid was accepted%", "bid_accepted"),
    ("You have been shortlisted%", "bid_shortlisted"),
    ("Your bid was not selected%", "bid_declined"),
    ("Another tutor was chosen%", "bid_declined"),
    # The only one that is not a fixed string: "{name} bid ৳{amount} on your
    # post". Anchored on the tail, so a tutor named "Shortlisted" cannot
    # collide with the rows above — which have already been claimed anyway.
    ("% on your post", "bid_placed"),
]


def upgrade() -> None:
    bind = op.get_bind()

    bind.execute(
        sa.text(
            """
            UPDATE notifications AS n
               SET post_id = p.id
              FROM tuition_posts AS p
             WHERE n.post_id IS NULL
               AND n.meta IS NOT NULL
               AND p.code = substring(n.meta from 'TB-[0-9]+')
            """
        )
    )

    for pattern, kind in KINDS:
        bind.execute(
            sa.text(
                """
                UPDATE notifications
                   SET kind = CAST(:kind AS notification_kind)
                 WHERE kind IS NULL
                   AND title LIKE :pattern
                """
            ),
            {"kind": kind, "pattern": pattern},
        )


def downgrade() -> None:
    """Deliberately empty.

    The backfill recovered information that was always implied by the row; a
    downgrade that cleared it again would be throwing data away to reach a
    worse state, not reversing a schema change. The columns themselves are
    dropped by the revision below this one.
    """
