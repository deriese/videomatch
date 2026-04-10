# Deployment Guide — calls.yourdomain.com

## Overview

```
Internet → Caddy (HTTPS, port 443)
              ├── /admin/*                    → FastAPI  [Caddy basicauth + X-Admin-Token header]
              ├── /auth/* /schedule/* /chat/*
              │   /push/* /turn/* /config
              │   /admin/* /ws/* /health      → FastAPI
              └── everything else             → Static frontend (SPA, built by frontend_node)

Host network: Coturn (UDP/TCP 3478, UDP 49152-65535 relay)
```

No separate `api.` subdomain is needed. Everything runs under one domain.

---

## Prerequisites

- A VPS with Ubuntu 22 or 24 (Hetzner CX21 or similar is fine for a small deployment)
- A domain with DNS control (e.g. `calls.yourdomain.com` → your server IP)
- Docker + Docker Compose v2 installed on the server
- Ports open in your firewall / cloud security group:

| Port | Protocol | Purpose |
|---|---|---|
| 22 | TCP | SSH |
| 80 | TCP | Caddy HTTP challenge (ACME) |
| 443 | TCP | HTTPS |
| 3478 | UDP | STUN/TURN |
| 3478 | TCP | TURN TCP fallback |
| 49152–65535 | UDP | TURN relay ports |

---

## Step 1 — Clone and configure

```bash
git clone <your-repo> /opt/videomatch
cd /opt/videomatch
cp .env.example .env
```

Edit `.env` and fill in **all** `CHANGE_ME` values:

| Variable | How to generate |
|---|---|
| `POSTGRES_PASSWORD` | `openssl rand -hex 24` |
| `JWT_SECRET` | `openssl rand -hex 64` (must be ≥ 32 chars) |
| `COTURN_SECRET` | `openssl rand -hex 32` |
| `COTURN_EXTERNAL_IP` | `curl -s ifconfig.me` |
| `COTURN_REALM` | `calls.yourdomain.com` |
| `COTURN_CLI_PASSWORD` | `openssl rand -hex 16` |
| `ADMIN_TOKEN` | `openssl rand -hex 32` |
| `VAPID_PRIVATE_KEY` | see below |
| `VAPID_PUBLIC_KEY` | see below |
| `DOMAIN` | `calls.yourdomain.com` |
| `ADMIN_BCRYPT` | see below |
| `APP_ENV` | `production` |
| `ALLOWED_ORIGINS` | `https://calls.yourdomain.com` |
| `REGISTER_RATE_LIMIT` | `1/5minutes` | Auto-applied in prod if left at dev default |
| `TURN_SERVER_HOST` | `calls.yourdomain.com` |

**VAPID keys:**
```bash
pip install pywebpush
python -m py_vapid --gen
# Creates private_key.pem and outputs a public key
python -c "from py_vapid import Vapid; v=Vapid.from_file('private_key.pem'); print(v.private_key_str())"
# Paste the output into VAPID_PRIVATE_KEY
# Paste the public key line into VAPID_PUBLIC_KEY
```

**Admin bcrypt hash** (for Caddy HTTP Basic Auth):
```bash
docker run --rm caddy:2-alpine caddy hash-password --plaintext 'choose-a-strong-password'
# Copy the $2a$... output into ADMIN_BCRYPT in .env
```

---

## Step 2 — Point DNS

Add an A record:
```
calls.yourdomain.com.  IN  A  <your-server-ip>
```

Wait for propagation (`dig calls.yourdomain.com` should return your IP).

---

## Step 3 — Start everything

The prod compose file handles migrations automatically via the `alembic_init` one-shot container,
which runs `alembic upgrade head` and must exit 0 before `api_fastapi` starts.

```bash
cd /opt/videomatch
docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d --build
```

On first run this will:
1. Build all images
2. Start PostgreSQL and wait for it to be healthy
3. Run `alembic upgrade head` (all 6 migrations)
4. Build the React frontend into the `frontend_dist` volume
5. Start FastAPI and Caddy
6. Start Coturn on the host network

Check logs:
```bash
docker compose logs -f caddy_proxy     # TLS certificate issuance
docker compose logs -f api_fastapi     # API startup, scheduler init
docker compose logs -f coturn          # TURN server
docker compose logs alembic_init       # Migration output (exits after run)
```

---

## Step 4 — Verify

```bash
# Basic health check
curl https://calls.yourdomain.com/health

# Runtime config (should return your MIN_ADVANCE_HOURS etc.)
curl https://calls.yourdomain.com/config

# TURN credentials (requires a valid Bearer token — test after registering a user)
# In browser DevTools: new RTCPeerConnection({iceServers:[{urls:"stun:calls.yourdomain.com:3478"}]})
# should complete ICE gathering without errors

# Admin stats (requires the password you set in ADMIN_BCRYPT)
curl -s -u admin:'your-password' \
     -H "X-Admin-Token: <ADMIN_TOKEN from .env>" \
     https://calls.yourdomain.com/admin/stats | python3 -m json.tool
```

---

## Firewall setup (ufw example)

```bash
ufw allow 22/tcp
ufw allow 80/tcp
ufw allow 443/tcp
ufw allow 3478/tcp
ufw allow 3478/udp
ufw allow 49152:65535/udp
ufw enable
```

---

## Updates

```bash
cd /opt/videomatch
git pull
docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d --build
```

The `alembic_init` container will run any new migrations automatically before the API restarts.
If a migration fails, `api_fastapi` will not start (the `depends_on: condition:
service_completed_successfully` in the prod compose file ensures this).

---

## Backups

PostgreSQL data lives in the `postgres_data` Docker volume. There is no automated backup job
configured. For a simple backup approach:

```bash
# Dump to file
docker exec db_postgres pg_dump -U appuser appdb > /opt/backups/appdb_$(date +%Y%m%d).sql

# Restore from dump
docker exec -i db_postgres psql -U appuser appdb < /opt/backups/appdb_20260101.sql
```

Consider a cron job or a dedicated backup tool (e.g. `pg_basebackup`, Barman, or Litestream-
equivalent for Postgres) for production use.

---

## Admin monitoring

The admin stats endpoint is at `/admin/stats`, protected by:
1. Caddy HTTP Basic Auth (browser password prompt) — uses `ADMIN_BCRYPT` from `.env`
2. `X-Admin-Token` header checked in FastAPI with `hmac.compare_digest` — uses `ADMIN_TOKEN`

```bash
curl -s -u admin:'password' \
     -H "X-Admin-Token: $ADMIN_TOKEN" \
     https://calls.yourdomain.com/admin/stats | python3 -m json.tool
```

Example response:
```json
{
  "server":     { "uptime": "2d 3h 14m", "env": "production" },
  "websockets": { "active_calls_both_peers": 2, "waiting_for_partner": 1, "chat_rooms_open": 5 },
  "users":      { "total_active": 47 },
  "matches":    { "created_today": 12, "cancel_rate_last_7d_pct": 8.3 }
}
```

---

## Security notes

- **Coturn** uses HMAC-SHA1 time-limited credentials (`use-auth-secret`). No username/password
  list exists on the server. Credentials expire after 1 hour.
- All RFC-1918 + loopback IPs are blocked as TURN relay targets, including IPv6 reserved ranges
  (`::1`, `fc00::/7`, `fe80::/10`, `::ffff:0:0/96`). The TURN server cannot be used to probe
  your internal network or local interfaces.
- `no-tcp-relay` limits relay to UDP (sufficient for WebRTC, reduces attack surface).
- Coturn's management CLI (`port 5766`) binds to `127.0.0.1` only.
- The `/admin` path requires both Caddy basicauth AND the `X-Admin-Token` header. Neither alone
  is sufficient.
- The FastAPI container runs as a non-root user (`appuser`).
- `APP_ENV=production` enables:
  - Startup validation: refuses to start if `JWT_SECRET` < 32 chars, or `ADMIN_TOKEN`/
    `COTURN_SECRET` are empty
  - JSON structured logging (WARNING level for libraries, INFO for app events)
  - `Secure` flag on the refresh token cookie
- **ALLOWED_ORIGINS** must be set to your domain in production (e.g. `https://calls.yourdomain.com`). If the value still contains a localhost address when `APP_ENV=production`, the startup validator will log a warning. API calls from production browsers will be blocked by CORS if this is wrong.
- The prod Caddyfile adds: `Strict-Transport-Security` (HSTS, 1 year), `Content-Security-Policy`,
  `X-Permitted-Cross-Domain-Policies`, and caps log rotation at 30 days to prevent unbounded
  IP address accumulation in access logs.
- Rate limiting keys read `X-Real-IP` from Caddy, not the TCP remote address. If you bypass
  Caddy and hit FastAPI directly, all requests share one rate limit bucket — don't expose port
  8000 externally.
