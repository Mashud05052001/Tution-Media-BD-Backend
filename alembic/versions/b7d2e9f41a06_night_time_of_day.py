"""Night as a fourth time of day

Guardians and tutors could only pick morning, afternoon or evening, and a lot
of tuition in practice happens after dinner — 8 to 10 pm — which "evening"
does not describe.

Upgrade is one additive statement. Postgres has no `DROP VALUE` for an enum,
so the downgrade rebuilds the type without it, moving any night rows to
evening first — the nearest slot, and the only lossy step, which is why it
is spelled out here.

Revision ID: b7d2e9f41a06
Revises: a4f17c9b20de
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "b7d2e9f41a06"
down_revision: str | Sequence[str] | None = "a4f17c9b20de"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("ALTER TYPE time_of_day ADD VALUE IF NOT EXISTS 'night'")


def downgrade() -> None:
    op.execute("UPDATE tuition_posts SET time_of_day = 'evening' WHERE time_of_day = 'night'")
    op.execute(
        "UPDATE tutor_profiles SET times_of_day = array_remove(times_of_day, 'night') "
        "WHERE 'night' = ANY(times_of_day)"
    )
    op.execute("ALTER TYPE time_of_day RENAME TO time_of_day_old")
    op.execute("CREATE TYPE time_of_day AS ENUM ('morning', 'afternoon', 'evening')")
    op.execute(
        "ALTER TABLE tuition_posts ALTER COLUMN time_of_day TYPE time_of_day "
        "USING time_of_day::text::time_of_day"
    )
    op.execute(
        "ALTER TABLE tutor_profiles ALTER COLUMN times_of_day TYPE time_of_day[] "
        "USING times_of_day::text[]::time_of_day[]"
    )
    op.execute("DROP TYPE time_of_day_old")
