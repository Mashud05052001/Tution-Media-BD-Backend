"""google-only auth: drop passwords and otp

Revision ID: 9439aa0a1180
Revises: 41bf28bc2fc2
Create Date: 2026-09-30 12:28:10.818394

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = '9439aa0a1180'
down_revision: Union[str, None] = '41bf28bc2fc2'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.drop_index(op.f('ix_otp_codes_phone'), table_name='otp_codes')
    op.drop_table('otp_codes')
    # Nothing could set phone_verified_at once the OTP flow went; a column
    # that is permanently null goes with it.
    op.drop_column('users', 'phone_verified_at')
    op.drop_column('users', 'password_hash')
    # Alembic does not autodetect check constraints. This one said an account
    # holds a phone or a Google id; a phone is no longer an identity, so it
    # describes a model that no longer exists. Accounts predating Google-only
    # auth keep their rows but can no longer sign in — they have no google_sub.
    op.drop_constraint('ck_users_has_an_identity', 'users', type_='check')


def downgrade() -> None:
    op.create_check_constraint(
        'ck_users_has_an_identity',
        'users',
        'phone IS NOT NULL OR google_sub IS NOT NULL',
    )
    op.add_column('users', sa.Column('password_hash', sa.VARCHAR(length=255), autoincrement=False, nullable=True))
    op.add_column('users', sa.Column('phone_verified_at', postgresql.TIMESTAMP(timezone=True), autoincrement=False, nullable=True))
    op.create_table('otp_codes',
    sa.Column('id', sa.INTEGER(), autoincrement=True, nullable=False),
    sa.Column('phone', sa.VARCHAR(length=14), autoincrement=False, nullable=False),
    sa.Column('code_hash', sa.VARCHAR(length=255), autoincrement=False, nullable=False),
    sa.Column('expires_at', postgresql.TIMESTAMP(timezone=True), autoincrement=False, nullable=False),
    sa.Column('consumed_at', postgresql.TIMESTAMP(timezone=True), autoincrement=False, nullable=True),
    sa.Column('created_at', postgresql.TIMESTAMP(timezone=True), server_default=sa.text('now()'), autoincrement=False, nullable=False),
    sa.PrimaryKeyConstraint('id', name=op.f('otp_codes_pkey'))
    )
    op.create_index(op.f('ix_otp_codes_phone'), 'otp_codes', ['phone'], unique=False)
