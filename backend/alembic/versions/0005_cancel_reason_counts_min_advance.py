"""cancel reason + cancelled_count + min_advance config

Revision ID: 0005
Revises: 0004
Create Date: 2025-01-01 00:00:04.000000
"""
from typing import Sequence, Union
import sqlalchemy as sa
from alembic import op

revision: str = "0005"
down_revision: Union[str, None] = "0004"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Cancel reason on matches
    op.execute(sa.text(
        "ALTER TABLE matches ADD COLUMN IF NOT EXISTS cancel_reason TEXT"
    ))
    op.execute(sa.text(
        "ALTER TABLE matches ADD COLUMN IF NOT EXISTS cancelled_by UUID REFERENCES users(id) ON DELETE SET NULL"
    ))
    # Per-user stats
    op.execute(sa.text(
        "ALTER TABLE users ADD COLUMN IF NOT EXISTS cancelled_count INTEGER NOT NULL DEFAULT 0"
    ))
    op.execute(sa.text(
        "ALTER TABLE users ADD COLUMN IF NOT EXISTS attended_count INTEGER NOT NULL DEFAULT 0"
    ))
    op.execute(sa.text(
        "ALTER TABLE users ADD COLUMN IF NOT EXISTS noshow_count INTEGER NOT NULL DEFAULT 0"
    ))


def downgrade() -> None:
    op.execute(sa.text("ALTER TABLE matches DROP COLUMN IF EXISTS cancel_reason"))
    op.execute(sa.text("ALTER TABLE matches DROP COLUMN IF EXISTS cancelled_by"))
    op.execute(sa.text("ALTER TABLE users DROP COLUMN IF EXISTS cancelled_count"))
    op.execute(sa.text("ALTER TABLE users DROP COLUMN IF EXISTS attended_count"))
    op.execute(sa.text("ALTER TABLE users DROP COLUMN IF EXISTS noshow_count"))
