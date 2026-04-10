"""create chat and push tables

Revision ID: 0003
Revises: 0002
Create Date: 2025-01-01 00:00:02.000000
"""
from typing import Sequence, Union
from alembic import op

revision: str = "0003"
down_revision: Union[str, None] = "0002"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE IF NOT EXISTS chat_messages (
            id         UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
            match_id   UUID        NOT NULL REFERENCES matches(id)  ON DELETE CASCADE,
            sender_id  UUID        NOT NULL REFERENCES users(id)    ON DELETE CASCADE,
            text       TEXT        NOT NULL,
            timestamp  TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)
    op.execute("CREATE INDEX IF NOT EXISTS ix_chat_match ON chat_messages (match_id)")

    op.execute("""
        CREATE TABLE IF NOT EXISTS push_subscriptions (
            id         UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
            user_id    UUID        NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            endpoint   TEXT        NOT NULL,
            p256dh     TEXT        NOT NULL,
            auth       TEXT        NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)
    op.execute("CREATE INDEX  IF NOT EXISTS ix_push_user   ON push_subscriptions (user_id)")
    op.execute("CREATE UNIQUE INDEX IF NOT EXISTS uq_push_endpoint ON push_subscriptions (endpoint)")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS push_subscriptions")
    op.execute("DROP TABLE IF EXISTS chat_messages")
