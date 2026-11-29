"""google sign-in: google_sub and optional phone

Revision ID: 41bf28bc2fc2
Revises: 4a30a66521c8
Create Date: 2026-09-30 11:58:25.223446

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '41bf28bc2fc2'
down_revision: Union[str, None] = '4a30a66521c8'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('users', sa.Column('google_sub', sa.String(length=64), nullable=True))
    op.alter_column('users', 'phone',
               existing_type=sa.VARCHAR(length=14),
               nullable=True)
    op.create_index(op.f('ix_users_google_sub'), 'users', ['google_sub'], unique=True)
    # Dropping NOT NULL from phone would otherwise allow a row with no way to
    # log in at all. Every account keeps at least one identity.
    op.create_check_constraint(
        'ck_users_has_an_identity',
        'users',
        'phone IS NOT NULL OR google_sub IS NOT NULL',
    )


def downgrade() -> None:
    # Note: restoring NOT NULL on phone fails while any Google-created account
    # still has none. Give those accounts a number, or delete them, first.
    op.drop_constraint('ck_users_has_an_identity', 'users', type_='check')
    op.drop_index(op.f('ix_users_google_sub'), table_name='users')
    op.alter_column('users', 'phone',
               existing_type=sa.VARCHAR(length=14),
               nullable=False)
    op.drop_column('users', 'google_sub')
