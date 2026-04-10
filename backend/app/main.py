"""
FastAPI application factory.

Changes vs original:
  - Rate limiter now uses get_real_ip() (reads X-Real-IP from Caddy) instead
    of get_remote_address() which read the Docker-internal proxy IP.
  - ContentSizeLimitMiddleware caps request bodies at settings.max_request_body_bytes
    (default 64 KiB) to prevent memory exhaustion from large JSON payloads.
  - Graceful shutdown: broadcasts a server-restart message to all open
    WebSocket rooms before the process exits.
  - Structured JSON logging configured when APP_ENV=production.
  - /config now also exposes turn_server_host so the frontend can replace
    the hardcoded Google STUN URL with the self-hosted Coturn endpoint.
"""
import logging
import logging.config
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from slowapi import Limiter, _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIMiddleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.types import ASGIApp

from app.config import settings
from app.dependencies import get_real_ip
from app.routers import admin, auth, chat, push, schedule, signaling, turn

log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Access-log noise filter — demotes frequent polling paths to DEBUG level so
# they don't flood INFO logs in production. Applies to uvicorn.access logger.
# ---------------------------------------------------------------------------

class _PollingFilter(logging.Filter):
    """Suppress high-frequency polling paths from the uvicorn access log.

    These endpoints are hit every few seconds by every connected client.
    Logging them at any level adds noise without value — they are pure
    background keep-alive traffic, not user-initiated actions.
    Return False to drop the record entirely.
    """
    _SKIP = frozenset([
        "/health",
        "/chat/unread",
        "/schedule/pending",
        "/schedule/availability/aggregate",
        "/config",
    ])

    def filter(self, record: logging.LogRecord) -> bool:
        msg = record.getMessage()
        for path in self._SKIP:
            if path in msg:
                return False   # drop — don't log at any level
        return True


logging.getLogger("uvicorn.access").addFilter(_PollingFilter())


# ---------------------------------------------------------------------------
# Logging — structured JSON in production, plain text in dev/test
# ---------------------------------------------------------------------------

def _configure_logging() -> None:
    if settings.app_env == "production":
        logging.config.dictConfig({
            "version": 1,
            "disable_existing_loggers": False,
            "formatters": {
                "json": {
                    "()": "logging.Formatter",
                    "fmt": '{"time":"%(asctime)s","level":"%(levelname)s",'
                           '"logger":"%(name)s","msg":%(message)r}',
                    "datefmt": "%Y-%m-%dT%H:%M:%S",
                }
            },
            "handlers": {
                "console": {
                    "class": "logging.StreamHandler",
                    "formatter": "json",
                }
            },
            "root": {"handlers": ["console"], "level": "INFO"},
        })
    else:
        # In dev, uvicorn configures the root logger when it starts.
        # Calling logging.basicConfig here would add a SECOND handler to root,
        # causing every log record to print twice. Let uvicorn own the root
        # handler; we only need to suppress specific noisy libraries below.
        pass

    # SQLAlchemy emits every query at INFO via sqlalchemy.engine.Engine and
    # related child loggers. Setting the top-level "sqlalchemy" namespace to
    # WARNING filters all sub-loggers (sqlalchemy.engine, sqlalchemy.engine.Engine,
    # sqlalchemy.pool, …) because Python's logger hierarchy inherits the level
    # from the nearest ancestor that has one set — so NOTSET children all defer
    # to this WARNING gate and no INFO records propagate to root.
    logging.getLogger("sqlalchemy").setLevel(logging.WARNING)


_configure_logging()


# ---------------------------------------------------------------------------
# Body-size limit middleware
# ---------------------------------------------------------------------------

class ContentSizeLimitMiddleware(BaseHTTPMiddleware):
    """
    Rejects requests whose Content-Length exceeds the configured limit before
    reading any body bytes.  WebSocket upgrades are exempted.
    """
    def __init__(self, app: ASGIApp, max_bytes: int) -> None:
        super().__init__(app)
        self._max = max_bytes

    async def dispatch(self, request: Request, call_next):
        # Skip WebSocket connections and requests with no declared body
        if request.headers.get("upgrade", "").lower() == "websocket":
            return await call_next(request)
        cl = request.headers.get("content-length")
        if cl and int(cl) > self._max:
            return Response(
                content=f"Request body too large (max {self._max} bytes)",
                status_code=413,
            )
        return await call_next(request)


# ---------------------------------------------------------------------------
# Rate limiter — key function reads X-Real-IP set by Caddy
# ---------------------------------------------------------------------------

limiter = Limiter(key_func=get_real_ip)


# ---------------------------------------------------------------------------
# Lifespan: scheduler + graceful WS shutdown
# ---------------------------------------------------------------------------

@asynccontextmanager
async def lifespan(app: FastAPI):
    if settings.scheduler_enabled:
        from app.scheduler import scheduler, schedule_nightly_cleanup
        scheduler.start()
        schedule_nightly_cleanup()
        log.info("APScheduler started")

    yield

    # Notify all open WebSocket rooms that the server is restarting so
    # clients can display a meaningful message rather than a bare disconnect.
    try:
        from app.connection_manager import chat_manager, signaling_manager
        restart_msg = {"type": "server-restart", "retry_after": 15}
        for room_id in list(signaling_manager._rooms):
            await signaling_manager.broadcast(room_id, restart_msg, exclude=None)
        for room_id in list(chat_manager._rooms):
            await chat_manager.broadcast(room_id, restart_msg, exclude=None)
        log.info("Sent server-restart to all open WS rooms")
    except Exception as exc:
        log.warning("server-restart broadcast failed: %s", exc)

    if settings.scheduler_enabled:
        from app.scheduler import scheduler
        scheduler.shutdown(wait=False)
        log.info("APScheduler shut down")


# ---------------------------------------------------------------------------
# App
# ---------------------------------------------------------------------------

app = FastAPI(
    title="1:1 Video Matching API",
    version="0.5.0",
    lifespan=lifespan,
    docs_url="/docs" if settings.app_env == "development" else None,
    redoc_url="/redoc" if settings.app_env == "development" else None,
)

app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)
app.add_middleware(SlowAPIMiddleware)
app.add_middleware(
    ContentSizeLimitMiddleware,
    max_bytes=settings.max_request_body_bytes,
)

# CORS — always enabled, origins come from settings.allowed_origins.
# In dev/test, settings defaults to localhost origins; in production,
# set ALLOWED_ORIGINS=https://calls.yourdomain.com in .env.
# On a same-origin Caddy deployment CORS headers are not strictly required,
# but being explicit means the config is testable and the origin list is auditable.
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.allowed_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth.router)
app.include_router(schedule.router)
app.include_router(chat.router)
app.include_router(push.router)
app.include_router(signaling.router)
app.include_router(turn.router)
app.include_router(admin.router)


@app.get("/health", tags=["ops"])
async def health():
    return {"status": "ok"}


@app.get("/config", tags=["ops"])
async def get_config():
    """
    Public runtime config for the frontend (no auth required).

    turn_server_host is included so the frontend can build the self-hosted
    STUN URI (stun:<turn_server_host>:3478) instead of using Google's server.
    """
    return {
        "min_advance_hours": settings.min_advance_hours,
        "call_duration_minutes": 15,
        "turn_server_host": settings.turn_server_host,
    }
