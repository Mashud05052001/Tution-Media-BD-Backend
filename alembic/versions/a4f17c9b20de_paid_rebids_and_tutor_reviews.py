"""Paid rebids and tutor reviews

Two features, one revision, because both are additive and neither can be
deployed without the other half of this commit.

`bids.attempts` backfills to 1 rather than to the real historical count,
which is not recoverable: re-bidding has always updated the row in place, so
a bid placed four times looks exactly like one placed once. Everyone
therefore starts with one free attempt used, which is the generous reading
and the only one that cannot overcharge anybody.

`reviews` starts empty. `tutor_profiles.rating` and `review_count` already
existed and have always been null and 0 — nothing wrote them until now — so
there is nothing to reconcile and no backfill to do.

Revision ID: a4f17c9b20de
Revises: e2b86f1c93a7
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a4f17c9b20de"
down_revision: str | Sequence[str] | None = "e2b86f1c93a7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # --- paid rebids -----------------------------------------------------
    op.add_column(
        "bids",
        sa.Column(
            "attempts",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("1"),
        ),
    )
    op.add_column(
        "bids",
        sa.Column("rebid_paid_at", sa.DateTime(timezone=True), nullable=True),
    )

    # --- reviews ---------------------------------------------------------
    op.create_table(
        "reviews",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "post_id",
            sa.Integer(),
            sa.ForeignKey("tuition_posts.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "tutor_id",
            sa.Integer(),
            sa.ForeignKey("tutor_profiles.user_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "guardian_id",
            sa.Integer(),
            sa.ForeignKey("guardian_profiles.user_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("rating", sa.Integer(), nullable=False),
        sa.Column("comment", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("post_id", "guardian_id", name="uq_review_post_guardian"),
        sa.CheckConstraint("rating BETWEEN 1 AND 5", name="ck_review_rating_range"),
    )
    op.create_index("ix_reviews_post_id", "reviews", ["post_id"])
    op.create_index("ix_reviews_tutor_id", "reviews", ["tutor_id"])
    op.create_index("ix_reviews_guardian_id", "reviews", ["guardian_id"])


def downgrade() -> None:
    op.drop_index("ix_reviews_guardian_id", table_name="reviews")
    op.drop_index("ix_reviews_tutor_id", table_name="reviews")
    op.drop_index("ix_reviews_post_id", table_name="reviews")
    op.drop_table("reviews")
    op.drop_column("bids", "rebid_paid_at")
    op.drop_column("bids", "attempts")
