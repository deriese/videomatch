#!/bin/sh
# Run pending migrations (idempotent — safe to run on every startup and in
# parallel with the alembic_init container in prod), then start the app.
set -e
echo "[entrypoint] Running alembic upgrade head..."
alembic upgrade head
echo "[entrypoint] Migrations complete. Starting uvicorn..."
exec uvicorn app.main:app --host 0.0.0.0 --port 8000
