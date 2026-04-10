# VideoMatch — Architecture & Design Reference

This document is the authoritative reference for the system as it stands at launch. It is intended for the next developer who picks this up — not as a changelog, but as a map.

---

## What it does

Users register and post availability windows. The system automatically finds a partner with overlapping availability and the same language preference, notifies both via Web Push, and opens a private WebRTC video room at the scheduled time. Calls are structured: a 1-minute silent presence phase, then two 7-minute speaking turns (roles are deterministic from user IDs — no coordination needed). A persistent chat sidebar is available throughout.

---

## Architecture

All components run as Docker containers on a single VPS. No external cloud services.

```
Internet (HTTPS/443) → Caddy (reverse proxy, automatic TLS)
                           ├── /auth/* /schedule/* /chat/* /config
                           │   /push/* /turn/* /admin/* /ws/* /health  →  FastAPI (port 8000)
                           └── everything else  →  Static frontend (React PWA)

Host network →  Coturn (UDP/TCP 3478, UDP relay 49152–65535)
```

| Container | Image | Role |
|---|---|---|
| `caddy_proxy` | Caddy 2 | Reverse proxy, automatic HTTPS (Let's Encrypt), HTTP Basic Auth for /admin |
| `api_fastapi` | Python 3.12 / FastAPI | REST API, WebSocket gateway, APScheduler background jobs |
| `db_postgres` | PostgreSQL 16 | All persistent data, Alembic-managed schema |
| `coturn` | Coturn 4.6 | Self-hosted STUN/TURN for WebRTC relay |
| `frontend_node` | Node 22 / React + Vite | Dev: Vite dev server. Prod: one-shot build into volume |

In **production**, two additional one-shot containers run before the API:
- `alembic_init` — runs `alembic upgrade head` and must exit 0 before `api_fastapi` starts
- `frontend_node` — builds the React app into the `frontend_dist` volume; Caddy serves it statically

In **development**, `frontend_node` runs the Vite dev server continuously. Vite proxies all API paths to `api_fastapi:8000` (the Docker service name — not `localhost`). `VITE_API_TARGET=http://api_fastapi:8000` is set in `docker-compose.yml`.

**Single-process constraint:** `ConnectionManager._rooms` is an in-process dict. One uvicorn worker, one process. Handles hundreds of simultaneous calls easily (no media passes through the server). To scale horizontally: replace `_rooms` with Redis pub/sub — a targeted refactor of `connection_manager.py`, not a rewrite.

---

## Data model

```
users              — id, email, hashed_password, display_name, languages[],
                     is_active, is_banned, deleted_at, anonymised,
                     cancelled_count, attended_count, noshow_count, reputation_score

availabilities     — id, user_id, start_time, end_time,
                     status (pending / matched / expired / cancelled)

matches            — id, user1_id, user2_id, room_id (UUID), scheduled_time,
                     status (matched / joined / completed / cancelled / no_show),
                     cancel_reason, cancelled_by, created_at

chat_messages      — id, match_id, sender_id, text (≤2000 chars, CHECK constraint), timestamp

push_subscriptions — id, user_id, endpoint, p256dh, auth

refresh_tokens     — id, user_id, jti (UUID), expires_at, revoked, created_at
```

6 Alembic migrations (0001–0006). Migration 0006 adds `refresh_tokens`, `users.deleted_at`, `users.anonymised`, `chat_messages` CHECK constraint, and an index on `availability(end_time, status)`.

---

## Key design decisions

### Authentication

- **Argon2id** password hashing (`argon2-cffi`), explicit parameters: `time_cost=2`, `memory_cost=65536`, `parallelism=2`
- **JWT access tokens**: 15-minute lifetime, stored in memory client-side only (never localStorage)
- **Refresh tokens**: 30-day lifetime, HttpOnly cookie (`path=/auth`), with JTI rotation — each refresh revokes the old JTI and issues a new one. Using a revoked token returns 401.
- **Rate limiting** via `slowapi`: `AUTH_RATE_LIMIT` for login/refresh, `REGISTER_RATE_LIMIT` for registration (auto-tightened to `1/5minutes` if the dev default leaks to production). Keys read `X-Real-IP` (set by Caddy) — not the Docker-internal TCP address.
- **Production startup validation**: refuses to start if `JWT_SECRET` < 32 chars, `ADMIN_TOKEN` or `COTURN_SECRET` are empty. Issues a warning (non-fatal) if VAPID keys are absent or if `ALLOWED_ORIGINS` still contains localhost.
- **GDPR deletion**: `DELETE /auth/me` soft-deletes the account, revokes all refresh tokens, and removes pending availability slots.

### Matching

- FIFO within language groups — first compatible pair wins
- Language matching uses PostgreSQL array overlap (`&&`)
- Overlap guard: users cannot book two pending slots that overlap
- Pending slot cap: `max_pending_slots_per_user` (default 20), returns 429 if exceeded
- `min_advance_hours` is configurable per deployment (default 1.0h). The frontend reads it from `GET /config` on every dashboard load.

### Video calls

- WebRTC P2P. No media traffic through the server.
- Coturn as TURN relay fallback with hardened config:
  - `use-auth-secret`: HMAC-SHA1 time-limited credentials (1h TTL), no static user list
  - All RFC-1918, loopback, and IPv6 reserved ranges denied as relay targets (prevents SSRF)
  - `no-tcp-relay`, `no-multicast-peers`
  - Management CLI bound to `127.0.0.1:5766` only
- **Signaling protocol**: the server sends `peer-present` to the peer who just joined (if a partner was already in the room) and `peer-joined` to the peer already in the room. The caller (lower user-id string) sends the WebRTC offer in response to either message — never from `ws.onopen`. This eliminates the double-offer race condition.
- **Reconnect**: `peer-joined`/`peer-left` allow the caller to re-initiate WebRTC after a disconnect. `peer-left` is only broadcast if the disconnecting user has no other active WebSocket in the room.
- **Camera mute**: `track.stop()` releases the OS camera indicator. Re-enabling calls `getUserMedia` for a fresh track. Mic mute uses `track.enabled = false` (hardware stays on; industry standard).
- **Remote muting via `replaceTrack`**: silent AudioContext oscillator (audio), black 2×2 canvas at 1fps (video). Canvas is repainted by `setInterval` to prevent Safari from marking the track ended.
- **Call room** opens 5 minutes before `scheduled_time`. The server enforces this window (`EARLY_JOIN_WINDOW_MINUTES = 5` in `signaling.py`).

### Call flow (client-side)

All phases are computed from `Date.now()` vs `match.scheduled_time`, independently on each client. No coordination needed. Phases survive reconnects and re-joins.

| Phase | Timing | Both users see |
|---|---|---|
| `waiting` | Before `scheduled_time` | Black overlay, countdown to start. Remote audio/video muted. |
| `present` | 0:00 – 1:00 | "Be present together — no talking yet" |
| `speakA` | 1:00 – 8:00 | Speaker/listener roles (deterministic: lower user-id speaks first) |
| `speakB` | 8:00 – 15:00 | Roles swap |

### Chat

- Persistent WebSocket per match, survives the call lifecycle (works before and after the call)
- Message length capped at 2000 chars at the WS layer and by a DB `CHECK` constraint
- History retained for `chat_history_days` (default 30 days, configurable in `config.py`)
- Unread badge polled every 15 seconds from the dashboard
- Chat WS reconnects automatically if dropped; re-fetches history on reconnect to surface missed messages

### Scheduling / background jobs

- APScheduler with SQLAlchemy jobstore (PostgreSQL) — survives server restarts
- Reminder push notification at `scheduled_time − 15 min`
- No-show check at `scheduled_time + 20 min`. If status is still `matched`: no-show for both. If `joined`: match marked `completed`, `attended_count` incremented.
- Nightly cleanup: deletes expired pending slots and purges revoked/expired refresh tokens older than 7 days
- `misfire_grace_time=3600` on individual jobs — up to 1 hour of server downtime before a job is silently skipped

### Push notifications

- VAPID Web Push (W3C standard, no Firebase)
- `pywebpush` library; credentials stored per user/device in `push_subscriptions`
- Stale subscriptions (410 from push service) are automatically pruned

### Admin

- `GET /admin/stats` and `GET /admin/health` require Caddy HTTP Basic Auth AND `X-Admin-Token` header (checked with `hmac.compare_digest`)
- Returns: live WS room counts, match stats, 7-day cancellation rate, uptime

### Request safety

- `ContentSizeLimitMiddleware`: all bodies capped at `max_request_body_bytes` (default 64 KiB), returns 413 before the body is fully read
- Polling endpoints excluded from uvicorn access logs to keep logs readable

---

## API surface

| Method | Path | Auth | Purpose |
|---|---|---|---|
| POST | `/auth/register` | — | Register (rate limited) |
| POST | `/auth/login` | — | Login → access token + refresh cookie |
| POST | `/auth/refresh` | Cookie | Rotate JTI, return new access token |
| POST | `/auth/logout` | Cookie | Revoke JTI, clear cookie |
| GET | `/auth/me` | Bearer | Current user profile |
| DELETE | `/auth/me` | Bearer | GDPR account deletion |
| POST | `/schedule/availability` | Bearer | Add slot (may trigger match) |
| GET | `/schedule/pending` | Bearer | List pending slots |
| DELETE | `/schedule/availability/{id}` | Bearer | Delete pending slot |
| GET | `/schedule/matches` | Bearer | List matches (last 30 days) |
| DELETE | `/schedule/match/{id}` | Bearer | Cancel match (reason required) |
| GET | `/schedule/match/{id}/ical` | Bearer or ?token= | iCal download |
| GET | `/schedule/availability/aggregate` | Bearer | Anonymised heatmap of others' availability |
| GET | `/chat/{match_id}/history` | Bearer | Chat history for a match |
| GET | `/chat/unread` | Bearer | Unread count since timestamp |
| POST | `/push/subscribe` | Bearer | Register push subscription |
| DELETE | `/push/unsubscribe` | Bearer | Remove push subscription |
| GET | `/turn/credentials` | Bearer | HMAC TURN credentials (1h TTL) |
| GET | `/vapid-public-key` | — | VAPID public key for browser subscription |
| GET | `/config` | — | Runtime config: `min_advance_hours`, `turn_server_host`, `call_duration_minutes` |
| GET | `/health` | — | Liveness probe |
| WS | `/ws/chat/{match_id}` | ?token= | Live chat |
| WS | `/ws/signaling/{room_id}` | ?token= | WebRTC signaling relay |
| GET | `/admin/stats` | Basic Auth + X-Admin-Token | Live stats |
| GET | `/admin/health` | Basic Auth + X-Admin-Token | Admin liveness |

---

## Test suite

~167 tests across 12 files. Run with:

```bash
docker compose -f docker-compose.test.yml run --rm test_runner
```

`pytest.ini` sets `REGISTER_RATE_LIMIT=999/minute` and `AUTH_RATE_LIMIT=999/minute` via `pytest-env` before any module is imported. This is required because `slowapi`'s in-memory counter is a module-level singleton — without this, tests exhaust the rate limit bucket and get spurious 429s.

| File | Covers |
|---|---|
| `test_auth.py` | Registration, login, token refresh, logout, edge cases |
| `test_schedule.py` | Availability, matching, cancellation, overlap guard, iCal, /config |
| `test_chat.py` | WebSocket chat, history, permissions, unread count |
| `test_signaling.py` | Signaling relay, auth, time window, room-full rejection |
| `test_turn.py` | HMAC credential generation and validation |
| `test_push.py` | Push subscription lifecycle |
| `test_noshow.py` | APScheduler no-show/completed job logic |
| `test_security.py` | Timing-safe comparison, token validation |
| `test_admin.py` | Admin stats, auth enforcement |
| `test_review_fixes.py` | Security hardening regression: JTI rotation, GDPR deletion, pending slot cap, chat length, cleanup, FIFO matching, body size, migration chain |

---

## Frontend

Single-page React PWA, no UI framework.

**Pages:** `LoginPage`, `DashboardPage` (schedule + chat tabs), `CallPage` (video + chat sidebar).

**Components:** `WeekCalendar` (drag-to-create availability blocks, staged commit, aggregate heat overlay showing others' availability), `ChatPanel` (per-partner chat history with unread indicators).

**`useWebRTC.js`** manages the full WebRTC lifecycle: media acquisition, ICE server fetch, signaling WebSocket, offer/answer exchange, ICE candidate relay, mute state, reconnect on WS close, and clean teardown.

---

## Known gaps and future work

These are intentional deferments, not bugs. Listed roughly by priority.

### Should be addressed soon

**iCal `?token=` in logs** — `GET /schedule/match/{id}/ical` accepts an access token as a query parameter for browser `<a href>` compatibility. This token appears in Caddy's access log in plaintext. The 15-minute access token TTL bounds the risk. Full fix: a `POST /schedule/match/{id}/ical-token` endpoint that issues a short-lived single-use download token, and a redirect to strip it from the URL.

**WebSocket token not re-validated mid-connection** — Tokens are verified at WS handshake time only. A stolen token can be used to join a signaling room for the remainder of its 15-minute validity window. Mitigation: periodic server `ping` with client-side token refresh and re-connect if the token is near expiry.

**`ChatPanel.jsx` WS has no reconnect** — If the chat WebSocket drops while the user is on the dashboard (not in a call), it silently stops delivering messages until page reload. The in-call chat WS (`CallPage`) does reconnect. `ChatPanel` should be updated to match.

**Google Fonts CDN in `App.css`** — `@import url('https://fonts.googleapis.com/...')` violates the no-external-cloud principle and sends user IPs to Google. Self-host the font files instead.

**No test coverage for `/schedule/availability/aggregate`** — Slot rounding, edge cases for users with no languages, and the 7-day horizon are untested. Add to `test_schedule.py`.

### Nice to have

**User misbehaviour reporting** — There is no mechanism for users to report inappropriate behaviour during a call. A `reports` table (reporter_id, reported_user_id, match_id, reason, timestamp, status) with a `POST /report` endpoint and an admin review flow (`GET /admin/reports`) would be the natural addition. The `reputation_score` field on `User` is already present for this purpose.

**APScheduler 3.x → 4.x** — APScheduler 3.10.4 is the last 3.x release (maintenance-only). Version 4.x has an async-native API but is a non-trivial migration. The version pin in `requirements.txt` should have a comment explaining this. Not a blocking issue.

**`asyncpg` and `SQLAlchemy` version pins** — Both have newer releases with bug fixes. Worth reviewing before the next major feature cycle.

**`pywebpush` dependency** — `pywebpush` wraps `py_vapid`, which was archived in 2023. Functional but unmaintained. Consider switching to a maintained alternative or maintaining a fork if a CVE appears.

**Horizontal scaling** — Requires replacing `ConnectionManager._rooms` (in-process dict) with Redis pub/sub. The refactor is contained to `connection_manager.py` (~150 lines). All other code is already async and stateless.

**Email verification** — Registration accepts any email address without verification. Intentional for now (no email server configured), but opens the door to disposable addresses.

**E2E-encrypted chat** — Messages are stored in plaintext in PostgreSQL. Retrofittable with a key-exchange step at call start, but requires careful UX (key loss = message loss).

**PostgreSQL backup automation** — No automated backup job is configured. See DEPLOYMENT.md for a manual `pg_dump` approach. For production, set up `pg_basebackup` or a cron-driven dump to offsite storage.

### Documented non-features (intentional)

- No email server / transactional email (push only)
- Single-process WebSocket manager (by design for simplicity; Redis path documented above)
- Admin stats are per-worker (documented limitation of in-process state)
