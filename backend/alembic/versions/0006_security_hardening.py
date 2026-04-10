"""security hardening: refresh token jti table, user delete fields, chat length check

Revision ID: 0006
Revises: 0005
Create Date: 2025-01-01 00:00:05.000000

Changes:
  - refresh_tokens table for jti-based invalidation / rotation
  - users.deleted_at  (soft-delete timestamp)
  - users.anonymised  (marks PII-scrubbed accounts)
  - chat_messages CHECK (char_length(text) <= 2000)
  - availabilities: index on (user_id, status) for slot-limit query performance
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0006"
down_revision: Union[str, None] = "0005"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # ------------------------------------------------------------------
    # refresh_tokens — one row per active refresh token (jti tracking)
    # ------------------------------------------------------------------
    op.execute(sa.text("""
        CREATE TABLE IF NOT EXISTS refresh_tokens (
            jti         UUID PRIMARY KEY,
            user_id     UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            expires_at  TIMESTAMPTZ NOT NULL,
            revoked     BOOLEAN NOT NULL DEFAULT FALSE,
            created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
    """))
    op.execute(sa.text(
        "CREATE INDEX IF NOT EXISTS ix_refresh_tokens_user ON refresh_tokens(user_id)"
    ))
    op.execute(sa.text(
        "CREATE INDEX IF NOT EXISTS ix_refresh_tokens_expires ON refresh_tokens(expires_at)"
    ))

    # ------------------------------------------------------------------
    # users — soft-delete support (GDPR right to erasure)
    # ------------------------------------------------------------------
    op.execute(sa.text(
        "ALTER TABLE users ADD COLUMN IF NOT EXISTS deleted_at TIMESTAMPTZ"
    ))
    op.execute(sa.text(
        "ALTER TABLE users ADD COLUMN IF NOT EXISTS anonymised BOOLEAN NOT NULL DEFAULT FALSE"
    ))

    # ------------------------------------------------------------------
    # chat_messages — enforce 2000-char maximum at the DB layer
    # ------------------------------------------------------------------
    op.execute(sa.text(
        "ALTER TABLE chat_messages "
        "ADD CONSTRAINT chk_chat_message_length "
        "CHECK (char_length(text) <= 2000)"
    ))

    # ------------------------------------------------------------------
    # availabilities — faster pending-count-per-user queries
    # ------------------------------------------------------------------
    op.execute(sa.text(
        "CREATE INDEX IF NOT EXISTS ix_avail_user_status "
        "ON availabilities(user_id, status)"
    ))


def downgrade() -> None:
    op.execute(sa.text("DROP INDEX IF EXISTS ix_avail_user_status"))
    op.execute(sa.text(
        "ALTER TABLE chat_messages DROP CONSTRAINT IF EXISTS chk_chat_message_length"
    ))
    op.execute(sa.text("ALTER TABLE users DROP COLUMN IF EXISTS anonymised"))
    op.execute(sa.text("ALTER TABLE users DROP COLUMN IF EXISTS deleted_at"))
    op.execute(sa.text("DROP TABLE IF EXISTS refresh_tokens"))
