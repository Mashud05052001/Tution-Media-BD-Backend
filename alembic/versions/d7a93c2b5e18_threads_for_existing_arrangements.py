"""open threads for arrangements that predate messaging

Accepting or shortlisting a bid now opens a conversation, so both sides find
one waiting. Every decision made before that happened has none, which leaves
the people who need it most — tutors already hired — with a "Message" button
that cannot be shown and no way to reach the guardian except the phone number.

This creates exactly the threads the live rule would have created: one per
(post, tutor) for every accepted or shortlisted bid. They start empty, which is
indistinguishable from a thread opened a second ago and never written in.

ON CONFLICT DO NOTHING rather than a NOT EXISTS filter, so the unique
constraint is the thing deciding, and re-running is harmless.

Revision ID: d7a93c2b5e18
Revises: c3e5d81a7f42
Create Date: 2026-10-01

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'd7a93c2b5e18'
down_revision: Union[str, None] = 'c3e5d81a7f42'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.get_bind().execute(
        sa.text(
            """
            INSERT INTO conversations (post_id, guardian_id, tutor_id)
            SELECT b.post_id, p.guardian_id, b.tutor_id
              FROM bids AS b
              JOIN tuition_posts AS p ON p.id = b.post_id
             WHERE b.status IN ('accepted', 'shortlisted')
            ON CONFLICT (post_id, tutor_id) DO NOTHING
            """
        )
    )


def downgrade() -> None:
    """Deliberately empty.

    These threads are now indistinguishable from ones opened normally, and
    some may since have been written in. Deleting them by rule would take
    real conversations with them.
    """
