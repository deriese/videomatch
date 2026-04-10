"""
WebSocket connection manager.

Changes vs original:
  - connect() now accepts an optional user_id.  If the room already contains a
    connection from the same user (stale tab / React StrictMode double-mount)
    it is cleanly evicted before the new one is accepted.  This prevents a
    double-mount from occupying both room slots and locking out the real partner.
"""
import logging
from collections import defaultdict

from fastapi import WebSocket

log = logging.getLogger(__name__)


class ConnectionManager:
    def __init__(self, max_per_room: int = 2):
        self._rooms: dict[str, list[WebSocket]] = defaultdict(list)
        # Maps room_id → {websocket: user_id_str}
        self._user_map: dict[str, dict[WebSocket, str | None]] = defaultdict(dict)
        self._max = max_per_room

    async def connect(
        self, room_id: str, websocket: WebSocket, user_id: str | None = None
    ) -> bool:
        """Accept and register the WebSocket.

        If user_id is given and a stale connection from the same user already
        exists in the room, it is closed and evicted first — this makes
        reconnects and React StrictMode double-mounts work correctly.

        Returns False only if the room is full after eviction.
        """
        room = self._rooms[room_id]

        # Evict any stale connection from the same user
        if user_id:
            stale = [ws for ws, uid in self._user_map[room_id].items() if uid == user_id]
            for ws in stale:
                log.debug("Evicting stale WS for user=%s room=%s", user_id, room_id)
                try:
                    await ws.close(code=4000, reason="Reconnected from another tab")
                except Exception:
                    pass
                self.disconnect(room_id, ws)
            room = self._rooms[room_id]   # re-read after eviction

        if len(room) >= self._max:
            await websocket.close(code=4004, reason="Room full")
            return False

        await websocket.accept()
        self._rooms[room_id].append(websocket)
        self._user_map[room_id][websocket] = user_id
        log.debug("WS connected  room=%s  total=%d", room_id, len(self._rooms[room_id]))
        return True

    def disconnect(self, room_id: str, websocket: WebSocket) -> None:
        room = self._rooms.get(room_id, [])
        if websocket in room:
            room.remove(websocket)
        self._user_map.get(room_id, {}).pop(websocket, None)
        if not room:
            self._rooms.pop(room_id, None)
            self._user_map.pop(room_id, None)
        log.debug("WS disconnected room=%s  remaining=%d", room_id, len(self._rooms.get(room_id, [])))

    async def broadcast(self, room_id: str, payload: dict, exclude: "WebSocket | None") -> None:
        """Send payload to all connections in the room except the sender (None = send to all)."""
        for ws in list(self._rooms.get(room_id, [])):
            if exclude is None or ws is not exclude:
                try:
                    await ws.send_json(payload)
                except Exception:
                    log.warning("Failed to send to WS in room=%s, removing", room_id)
                    self.disconnect(room_id, ws)

    def room_size(self, room_id: str) -> int:
        return len(self._rooms.get(room_id, []))

    def has_user(self, room_id: str, user_id: str) -> bool:
        """Return True if user_id has at least one active connection in room_id."""
        return user_id in self._user_map.get(room_id, {}).values()


# Singleton instances — imported by routers
chat_manager = ConnectionManager(max_per_room=2)
signaling_manager = ConnectionManager(max_per_room=2)
