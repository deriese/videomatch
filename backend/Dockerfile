FROM python:3.12-slim

WORKDIR /app

# Install system dependencies
RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc \
    libpq-dev \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# Run as non-root user (review 2026 — reduces blast radius if FastAPI is compromised)
RUN addgroup --system appgroup && adduser --system --ingroup appgroup --no-create-home appuser
RUN chown -R appuser:appgroup /app
USER appuser

# entrypoint.sh runs `alembic upgrade head` (idempotent) then starts uvicorn.
# This ensures migrations always run in dev/staging. In production the
# alembic_init init-container runs first, so this is a harmless no-op second run.
ENTRYPOINT ["sh", "./entrypoint.sh"]
