# VideoMatch

Self-hosted platform for scheduled 1:1 video calls. Users post availability; the system matches partners automatically, notifies via Web Push, and opens a private WebRTC room at the scheduled time.

See **ABOUT.md** for architecture and design decisions.
See **DEPLOYMENT.md** for production setup.

---

## Local development

### Prerequisites
- Docker + Docker Compose v2

### Start

```bash
cp .env.example .env
# Edit .env — at minimum set POSTGRES_PASSWORD and JWT_SECRET
# Generate a secret: openssl rand -hex 64

docker compose up --build
```

App is at `http://localhost`. Vite dev server runs with HMR.
API docs (dev only): `http://localhost/docs`

### Test with two browser tabs

Register two accounts in separate tabs. Add overlapping availability from both — they match immediately. The call room opens 5 minutes before the scheduled time.

### Test between two devices on the same LAN

On the second device use `http://<host-ip>`. WebRTC will use direct P2P (no TURN needed on a LAN).

---

## Running the test suite

```bash
docker compose -f docker-compose.test.yml run --rm test_runner
# With coverage:
docker compose -f docker-compose.test.yml run --rm test_runner pytest --cov=app --cov-report=term-missing
# Clean up after:
docker compose -f docker-compose.test.yml down -v
```

The test container starts its own isolated PostgreSQL instance. No local Python needed.

---

## Project structure

```
.
├── backend/
│   ├── app/
│   │   ├── main.py              — FastAPI app, middleware, lifespan
│   │   ├── config.py            — All settings (pydantic-settings + .env)
│   │   ├── database.py          — Async SQLAlchemy engine + session
│   │   ├── models.py            — ORM models
│   │   ├── schemas.py           — Pydantic request/response schemas
│   │   ├── security.py          — Argon2id hashing, JWT helpers
│   │   ├── dependencies.py      — FastAPI dependency injection
│   │   ├── connection_manager.py — In-process WebSocket room manager
│   │   ├── scheduler.py         — APScheduler jobs (reminders, no-show, cleanup)
│   │   └── routers/
│   │       ├── auth.py          — /auth
│   │       ├── schedule.py      — /schedule (availability + matching)
│   │       ├── chat.py          — /chat REST + WS
│   │       ├── signaling.py     — /ws/signaling (WebRTC relay)
│   │       ├── turn.py          — /turn/credentials
│   │       ├── push.py          — /push (Web Push subscriptions)
│   │       └── admin.py         — /admin/stats, /admin/health
│   ├── alembic/versions/        — 6 migrations (0001–0006)
│   └── tests/                   — ~167 tests across 12 files
├── frontend/src/
│   ├── pages/                   — LoginPage, DashboardPage, CallPage
│   ├── components/              — WeekCalendar, ChatPanel
│   └── hooks/useWebRTC.js       — Full WebRTC lifecycle (offer/answer, ICE, mute, reconnect)
├── coturn/                      — Coturn 4.6 Dockerfile + hardened config
├── Caddyfile                    — Dev reverse proxy
├── Caddyfile.prod               — Production (HTTPS, HSTS, CSP, log rotation)
├── docker-compose.yml           — Dev stack
├── docker-compose.prod.yml      — Production overrides (migrations, static build)
├── docker-compose.test.yml      — Isolated test stack
└── .env.example                 — Every configurable variable, documented
```

---

## Adding a database migration

```bash
# Generate (from inside container or with venv)
docker compose exec api_fastapi alembic revision --autogenerate -m "describe_change"
docker compose exec api_fastapi alembic upgrade head
```

In production the `alembic_init` one-shot container runs migrations automatically before the API starts.
