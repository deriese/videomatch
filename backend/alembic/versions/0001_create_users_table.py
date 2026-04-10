"""create users table

Revision ID: 0001
Revises:
Create Date: 2025-01-01 00:00:00.000000
"""
from typing import Sequence, Union
from alembic import op

revision: str = "0001"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE IF NOT EXISTS users (
            id               UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
            email            TEXT        NOT NULL,
            hashed_password  TEXT        NOT NULL,
            display_name     VARCHAR(64) NOT NULL,
            language         VARCHAR(10) NOT NULL,
            is_active        BOOLEAN     NOT NULL DEFAULT true,
            is_banned        BOOLEAN     NOT NULL DEFAULT false,
            is_verified      BOOLEAN     NOT NULL DEFAULT false,
            reputation_score INTEGER     NOT NULL DEFAULT 0,
            created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
            last_login       TIMESTAMPTZ
        )
    """)
    op.execute("CREATE UNIQUE INDEX IF NOT EXISTS ix_users_email ON users (email)")


def downgrade() -> None:
    op.execute("DROP INDEX  IF EXISTS ix_users_email")
    op.execute("DROP TABLE  IF EXISTS users")
