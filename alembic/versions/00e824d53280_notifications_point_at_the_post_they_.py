"""notifications point at the post they are about

A notification said what happened but not where to go, so the bell could only
ever be a list of text. The column gives every new row a target the client can
link to.

Existing rows keep a null post_id and stay unlinked. Backfilling them is
possible — the code is in `meta` — but it would mean parsing a display string
to recover an id, which is worth less than leaving a handful of old rows plain.

ondelete='SET NULL' rather than CASCADE: deleting a post should not delete the
history of what happened on it, it should just stop the link going anywhere.

Revision ID: 00e824d53280
Revises: 944130dfa215
Create Date: 2026-10-01 13:16:43.104578

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '00e824d53280'
down_revision: Union[str, None] = '944130dfa215'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# Named explicitly so downgrade can drop it. Autogenerate leaves this as None,
# which renders a directive that cannot run.
FK = "fk_notifications_post_id_tuition_posts"


def upgrade() -> None:
    op.add_column('notifications', sa.Column('post_id', sa.Integer(), nullable=True))
    op.create_foreign_key(
        FK, 'notifications', 'tuition_posts', ['post_id'], ['id'], ondelete='SET NULL'
    )


def downgrade() -> None:
    op.drop_constraint(FK, 'notifications', type_='foreignkey')
    op.drop_column('notifications', 'post_id')
