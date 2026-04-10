import uuid
from datetime import datetime
from typing import List, Optional

from pydantic import BaseModel, EmailStr, field_validator

SUPPORTED_LANGUAGES = ["de", "en", "tr", "ar", "ru", "pl", "it", "fr", "es", "fa", "ro", "nl"]
LANGUAGE_LABELS = {
    "de": "DE", "en": "EN", "tr": "TR", "ar": "AR", "ru": "RU",
    "pl": "PL", "it": "IT", "fr": "FR", "es": "ES", "fa": "FA",
    "ro": "RO", "nl": "NL",
}


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------

class RegisterRequest(BaseModel):
    email: EmailStr
    password: str
    display_name: str
    languages: List[str] = ["en"]

    @field_validator("password")
    @classmethod
    def password_strength(cls, v: str) -> str:
        if len(v) < 8:
            raise ValueError("Password must be at least 8 characters")
        return v

    @field_validator("display_name")
    @classmethod
    def display_name_length(cls, v: str) -> str:
        v = v.strip()
        if len(v) < 2 or len(v) > 64:
            raise ValueError("display_name must be between 2 and 64 characters")
        return v

    @field_validator("languages")
    @classmethod
    def validate_languages(cls, v: list) -> list:
        if not v:
            raise ValueError("At least one language is required")
        if len(v) > 5:
            raise ValueError("At most 5 languages are allowed")
        invalid = [lang for lang in v if lang not in SUPPORTED_LANGUAGES]
        if invalid:
            raise ValueError(f"Unsupported language codes: {invalid}")
        return list(dict.fromkeys(v))


class LoginRequest(BaseModel):
    email: EmailStr
    password: str


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"


class UserPublic(BaseModel):
    id: uuid.UUID
    email: str
    display_name: str
    languages: List[str]
    is_verified: bool
    reputation_score: int
    attended_count: int
    noshow_count: int
    cancelled_count: int
    created_at: datetime

    model_config = {"from_attributes": True}


# ---------------------------------------------------------------------------
# Scheduling
# ---------------------------------------------------------------------------

class AvailabilityRequest(BaseModel):
    start_time: datetime
    end_time: datetime

    @field_validator("start_time", "end_time", mode="after")
    @classmethod
    def require_timezone(cls, v: datetime) -> datetime:
        if v.tzinfo is None:
            raise ValueError("datetime must be timezone-aware (include UTC offset or Z suffix)")
        return v

    @field_validator("end_time")
    @classmethod
    def end_after_start(cls, v: datetime, info) -> datetime:
        start = info.data.get("start_time")
        if start and v <= start:
            raise ValueError("end_time must be after start_time")
        return v


class MatchInfo(BaseModel):
    match_id: uuid.UUID
    partner_id: uuid.UUID
    partner_display_name: str
    scheduled_time: datetime
    room_id: uuid.UUID
    status: str
    cancel_before: Optional[datetime] = None
    cancel_reason: Optional[str] = None
    cancelled_by_me: bool = False


class AvailabilityResponse(BaseModel):
    id: uuid.UUID
    start_time: Optional[datetime] = None
    end_time: Optional[datetime] = None
    status: str
    match: Optional[MatchInfo] = None


class CancelMatchRequest(BaseModel):
    reason: str

    @field_validator("reason")
    @classmethod
    def validate_reason(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("Cancellation reason is required")
        if len(v) > 500:
            raise ValueError("Reason must be at most 500 characters")
        return v


# ---------------------------------------------------------------------------
# Chat
# ---------------------------------------------------------------------------

class ChatMessageOut(BaseModel):
    id: uuid.UUID
    match_id: uuid.UUID
    sender_id: uuid.UUID
    display_name: str = ""
    text: str
    timestamp: datetime

    model_config = {"from_attributes": True}


# ---------------------------------------------------------------------------
# Push
# ---------------------------------------------------------------------------

class PushSubscribeRequest(BaseModel):
    endpoint: str
    p256dh: str
    auth: str


class PushSubscribeResponse(BaseModel):
    id: uuid.UUID
    status: str = "subscribed"
