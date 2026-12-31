"""telegram bot: chat ulash va muddat eslatmasi

Revision ID: e5a9c3b71d24
Revises: b7c4e1d2a9f0
Create Date: 2026-12-31 12:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'e5a9c3b71d24'
down_revision: Union[str, Sequence[str], None] = 'b7c4e1d2a9f0'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('users', sa.Column('telegram_chat_id', sa.BigInteger(), nullable=True))
    op.add_column('users', sa.Column('telegram_notify', sa.Boolean(), server_default=sa.true(), nullable=False))
    op.create_index('ix_users_telegram_chat_id', 'users', ['telegram_chat_id'], unique=True)
    op.add_column('assignments', sa.Column('due_reminded_at', sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column('assignments', 'due_reminded_at')
    op.drop_index('ix_users_telegram_chat_id', table_name='users')
    op.drop_column('users', 'telegram_notify')
    op.drop_column('users', 'telegram_chat_id')
