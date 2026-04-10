"""
TURN credential endpoint — /turn/credentials

Generates time-limited HMAC-SHA1 credentials for Coturn.

Coturn's REST API authentication:
  username = "<ttl_timestamp>:<user_id>"
  password = base64( HMAC-SHA1(COTURN_SECRET, username) )

The client uses these credentials with standard RTCPeerConnection iceServers.
Credentials expire after TTL seconds (default: 1 hour) to limit abuse.

Reference: https://github.com/coturn/coturn/wiki/turnserver#turn-rest-api
"""
import base64
import hashlib
import hmac
import time

from fastapi import APIRouter, Depends, HTTPException, status

from app.config import settings
from app.dependencies import get_current_user
from app.models import User

router = APIRouter(prefix="/turn", tags=["turn"])

# Credential TTL in seconds — 1 hour is standard for short-lived calls
TURN_TTL = 3600


@router.get("/credentials")
async def get_turn_credentials(current_user: User = Depends(get_current_user)):
    if not settings.coturn_secret:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="TURN server not configured",
        )

    # Timestamp at which the credential expires
    expiry = int(time.time()) + TURN_TTL
    username = f"{expiry}:{current_user.id}"

    # HMAC-SHA1 as required by Coturn's REST API
    mac = hmac.new(
        settings.coturn_secret.encode(),
        username.encode(),
        hashlib.sha1,
    )
    password = base64.b64encode(mac.digest()).decode()

    host = settings.turn_server_host
    return {
        "username": username,
        "password": password,
        "ttl": TURN_TTL,
        "uris": [
            f"turn:{host}:3478?transport=udp",
            f"turn:{host}:3478?transport=tcp",
            f"turns:{host}:5349",
        ],
    }
