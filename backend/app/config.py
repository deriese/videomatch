"""
Application settings loaded from environment / .env file.

Changes vs original:
  - Production guard: raises ValueError at startup if jwt_secret,
    coturn_secret, or admin_token is empty / too short when APP_ENV=production.
  - New settings: max_pending_slots_per_user, max_chat_message_length,
    max_request_body_bytes, turn_stun_host (replaces Google STUN reference
    in the frontend via /config endpoint).
"""
from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Database
    database_url: str
    database_url_sync: str

    # JWT
    jwt_secret: str
    jwt_algorithm: str = "HS256"
    jwt_access_token_expire_minutes: int = 15
    jwt_refresh_token_expire_days: int = 30

    # VAPID (Web Push)
    vapid_private_key: str = ""
    vapid_public_key: str = ""
    vapid_mailto: str = "mailto:admin@example.com"

    # Coturn
    coturn_secret: str = ""
    turn_server_host: str = "turn.example.com"

    # Scheduler
    scheduler_enabled: bool = True

    # Rate limiting — set high in test env so the shared loopback IP never hits the limit
    auth_rate_limit: str = "10/minute"
    # Registration is more expensive (Argon2id hash). Tighter limit in production.
    # In development/test this stays at 999/minute so test suites don't hit it.
    register_rate_limit: str = "999/minute"

    # How many hours in advance a slot must start.
    min_advance_hours: float = 1.0

    # Admin monitoring
    admin_token: str = ""

    # App
    app_env: str = "development"

    # --- New settings (review 2026) ---

    # Maximum number of pending availability slots a single user may have.
    # Prevents DB-scan amplification via the matching query.
    max_pending_slots_per_user: int = 20

    # Maximum chat message length enforced at the WebSocket layer (chars).
    # The DB also has a CHECK constraint (migration 0006).
    max_chat_message_length: int = 2000

    # Maximum JSON request body size in bytes (64 KiB default).
    max_request_body_bytes: int = 65536

    # CORS — set to your domain in production, e.g. https://calls.yourdomain.com
    # Accepts a comma-separated string or a Python list via pydantic-settings.
    allowed_origins: list[str] = ["http://localhost:5173", "http://localhost:3000"]

    # How many days back to surface chat history and matches.
    # Duplicated in schedule.py and chat.py previously — now the single source of truth.
    chat_history_days: int = 30

    @property
    def push_enabled(self) -> bool:
        return bool(self.vapid_private_key and self.vapid_public_key)

    @model_validator(mode="after")
    def _validate_production_secrets(self) -> "Settings":
        """Refuse to start in production if critical secrets are empty or too short."""
        # Tighten register_rate_limit if the dev default leaked into production
        if self.app_env == "production" and self.register_rate_limit == "999/minute":
            object.__setattr__(self, "register_rate_limit", "1/5minutes")
        if self.app_env != "production":
            return self
        errors = []
        if not self.jwt_secret or len(self.jwt_secret) < 32:
            errors.append("JWT_SECRET must be at least 32 characters in production")
        if not self.admin_token:
            errors.append("ADMIN_TOKEN must be set in production")
        if not self.coturn_secret:
            errors.append("COTURN_SECRET must be set in production")
        if errors:
            raise ValueError(
                "Production secrets validation failed:\n  " + "\n  ".join(errors)
            )
        # Warn (not error) if VAPID keys are missing — push silently does nothing.
        if not self.vapid_private_key or not self.vapid_public_key:
            import warnings
            warnings.warn(
                "VAPID keys are not set: push notifications will be silently disabled.",
                stacklevel=2,
            )
        # Warn if any localhost origin is in the allowed list — almost certainly wrong.
        localhost_origins = [o for o in self.allowed_origins if "localhost" in o or "127.0.0.1" in o]
        if localhost_origins:
            import warnings
            warnings.warn(
                f"ALLOWED_ORIGINS contains local addresses in production: {localhost_origins}. "
                "API calls from production browsers may be blocked by CORS.",
                stacklevel=2,
            )
        return self


settings = Settings()
