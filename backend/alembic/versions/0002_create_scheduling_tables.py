"""create scheduling tables

Revision ID: 0002
Revises: 0001
Create Date: 2025-01-01 00:00:01.000000
"""
from typing import Sequence, Union
from alembic import op

revision: str = "0002"
down_revision: Union[str, None] = "0001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Raw SQL only — keeps SQLAlchemy out of ENUM type management entirely,
    # which is the only reliable way to avoid "type already exists" on re-runs.
    op.execute("""
        DO $$ BEGIN
            CREATE TYPE availabilitystatus AS ENUM ('pending', 'matched');
        EXCEPTION WHEN duplicate_object THEN NULL;
        END $$
    """)
    op.execute("""
        DO $$ BEGIN
            CREATE TYPE matchstatus AS ENUM ('matched', 'joined', 'completed', 'no_show');
        EXCEPTION WHEN duplicate_object THEN NULL;
        END $$
    """)
    op.execute("""
        CREATE TABLE IF NOT EXISTS availabilities (
            id          UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
            user_id     UUID        NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            start_time  TIMESTAMPTZ NOT NULL,
            end_time    TIMESTAMPTZ NOT NULL,
            status      availabilitystatus NOT NULL DEFAULT 'pending',
            created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)
    op.execute("CREATE INDEX IF NOT EXISTS ix_availability_user     ON availabilities (user_id)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_availability_matching ON availabilities (start_time, status)")
    op.execute("""
        DO $$ BEGIN
            ALTER TABLE availabilities
                ADD CONSTRAINT uq_availability_user_start UNIQUE (user_id, start_time);
        EXCEPTION WHEN duplicate_table THEN NULL;
        END $$
    """)
    op.execute("""
        CREATE TABLE IF NOT EXISTS matches (
            id              UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
            user1_id        UUID        NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            user2_id        UUID        NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            scheduled_time  TIMESTAMPTZ NOT NULL,
            status          matchstatus NOT NULL DEFAULT 'matched',
            room_id         UUID        NOT NULL,
            created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)
    op.execute("CREATE INDEX IF NOT EXISTS ix_match_user1 ON matches (user1_id)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_match_user2 ON matches (user2_id)")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS matches")
    op.execute("DROP TABLE IF EXISTS availabilities")
    op.execute("DROP TYPE IF EXISTS matchstatus")
    op.execute("DROP TYPE IF EXISTS availabilitystatus")
