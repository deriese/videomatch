"""languages array + match cancelled status

Revision ID: 0004
Revises: 0003
Create Date: 2025-01-01 00:00:03.000000
"""
from typing import Sequence, Union
import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: Union[str, None] = "0003"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 1. Add 'cancelled' to matchstatus enum.
    #    PostgreSQL 12+ allows ALTER TYPE ADD VALUE inside a transaction.
    op.execute(sa.text("ALTER TYPE matchstatus ADD VALUE IF NOT EXISTS 'cancelled'"))

    # 2. Add languages[] column (keeps old language column temporarily)
    op.execute(sa.text(
        "ALTER TABLE users ADD COLUMN IF NOT EXISTS languages TEXT[] NOT NULL DEFAULT ARRAY['en']"
    ))
    # 3. Migrate old single-language string to array
    op.execute(sa.text(
        "UPDATE users SET languages = ARRAY[language]::TEXT[] WHERE language IS NOT NULL AND languages = ARRAY['en']"
    ))
    # 4. Drop old column
    op.execute(sa.text("ALTER TABLE users DROP COLUMN IF EXISTS language"))


def downgrade() -> None:
    op.execute(sa.text("ALTER TABLE users ADD COLUMN IF NOT EXISTS language TEXT NOT NULL DEFAULT 'en'"))
    op.execute(sa.text("UPDATE users SET language = languages[1]"))
    op.execute(sa.text("ALTER TABLE users DROP COLUMN IF EXISTS languages"))
    # PostgreSQL does not support DROP VALUE from an enum — downgrade would need recreation
