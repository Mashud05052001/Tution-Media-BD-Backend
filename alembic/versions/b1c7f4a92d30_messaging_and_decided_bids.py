"""messaging, and a record of when a bid was decided

Three things arrive together because they are one feature:

* `conversations` / `messages` — a thread per (post, tutor), so a guardian and
  the tutor they are considering can talk without either having to hand over a
  phone number first. Hung off the post rather than off the pair of people,
  because the same two can be in two unrelated arrangements.
* `bids.decided_at` — accepting a bid changed a status and nothing else, so
  "hired this morning" and "bid placed last week" were indistinguishable when
  ordering the Updates feed. Null on every existing row; the feed falls back to
  `created_at` for those rather than inventing a time.
* `notifications.kind` / `notifications.thread_id` — the bell knew what a row
  was about only from its wording. The kind lets the client route a decision to
  Updates and a message to its thread; existing rows keep a null kind and fall
  back to the post, exactly as they do today.

The enum is created explicitly rather than inline, because the same type name
would otherwise be emitted twice (once per column) on a server that already
has it.

Revision ID: b1c7f4a92d30
Revises: 00e824d53280
Create Date: 2026-10-01

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'b1c7f4a92d30'
down_revision: Union[str, None] = '00e824d53280'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

NOTIFICATION_KIND = sa.Enum(
    'bid_placed',
    'bid_shortlisted',
    'bid_accepted',
    'bid_declined',
    'message',
    name='notification_kind',
)

FK_THREAD = "fk_notifications_thread_id_conversations"


def upgrade() -> None:
    op.create_table(
        'conversations',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('post_id', sa.Integer(), nullable=False),
        sa.Column('guardian_id', sa.Integer(), nullable=False),
        sa.Column('tutor_id', sa.Integer(), nullable=False),
        sa.Column('last_message_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            'created_at',
            sa.DateTime(timezone=True),
            server_default=sa.text('now()'),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(['post_id'], ['tuition_posts.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(
            ['guardian_id'], ['guardian_profiles.user_id'], ondelete='CASCADE'
        ),
        sa.ForeignKeyConstraint(
            ['tutor_id'], ['tutor_profiles.user_id'], ondelete='CASCADE'
        ),
        sa.PrimaryKeyConstraint('id'),
        # Opening a chat twice, from either side, must land in the same place.
        sa.UniqueConstraint('post_id', 'tutor_id', name='uq_thread_post_tutor'),
    )
    op.create_index('ix_conversations_post_id', 'conversations', ['post_id'])
    op.create_index('ix_conversations_guardian_id', 'conversations', ['guardian_id'])
    op.create_index('ix_conversations_tutor_id', 'conversations', ['tutor_id'])

    op.create_table(
        'messages',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('conversation_id', sa.Integer(), nullable=False),
        sa.Column('sender_id', sa.Integer(), nullable=False),
        sa.Column('body', sa.Text(), nullable=False),
        sa.Column('read_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            'created_at',
            sa.DateTime(timezone=True),
            server_default=sa.text('now()'),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ['conversation_id'], ['conversations.id'], ondelete='CASCADE'
        ),
        sa.ForeignKeyConstraint(['sender_id'], ['users.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_messages_conversation_id', 'messages', ['conversation_id'])
    op.create_index('ix_messages_sender_id', 'messages', ['sender_id'])
    # A thread is read oldest-first for one conversation, and the unread count
    # filters the same rows.
    op.create_index(
        'ix_messages_thread_created', 'messages', ['conversation_id', 'created_at']
    )

    op.add_column(
        'bids', sa.Column('decided_at', sa.DateTime(timezone=True), nullable=True)
    )

    NOTIFICATION_KIND.create(op.get_bind(), checkfirst=True)
    op.add_column(
        'notifications',
        sa.Column('kind', NOTIFICATION_KIND, nullable=True),
    )
    op.add_column('notifications', sa.Column('thread_id', sa.Integer(), nullable=True))
    op.create_foreign_key(
        FK_THREAD,
        'notifications',
        'conversations',
        ['thread_id'],
        ['id'],
        ondelete='CASCADE',
    )


def downgrade() -> None:
    op.drop_constraint(FK_THREAD, 'notifications', type_='foreignkey')
    op.drop_column('notifications', 'thread_id')
    op.drop_column('notifications', 'kind')
    NOTIFICATION_KIND.drop(op.get_bind(), checkfirst=True)

    op.drop_column('bids', 'decided_at')

    op.drop_index('ix_messages_thread_created', table_name='messages')
    op.drop_index('ix_messages_sender_id', table_name='messages')
    op.drop_index('ix_messages_conversation_id', table_name='messages')
    op.drop_table('messages')

    op.drop_index('ix_conversations_tutor_id', table_name='conversations')
    op.drop_index('ix_conversations_guardian_id', table_name='conversations')
    op.drop_index('ix_conversations_post_id', table_name='conversations')
    op.drop_table('conversations')
