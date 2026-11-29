"""ask for the contact number on the post itself

A guardian's number lived only on their account, and an account created through
Google starts without one. So the one tutor who had earned the number — the one
whose bid was accepted — was shown "no number on their account yet", which is
the exact moment the product is supposed to deliver on its promise.

Asking on the post fixes that at the point where the guardian is already
thinking about this tuition, and lets them give a different contact per post:
one child's mother on one, the father on another.

Nullable, because posts made before this have no value to put here. Both the
board and the chat read `contact_phone or users.phone`, so those keep working
exactly as they did.

Revision ID: e2b86f1c93a7
Revises: d7a93c2b5e18
Create Date: 2026-10-02

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'e2b86f1c93a7'
down_revision: Union[str, None] = 'd7a93c2b5e18'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('tuition_posts', sa.Column('contact_phone', sa.String(length=14), nullable=True))


def downgrade() -> None:
    op.drop_column('tuition_posts', 'contact_phone')
