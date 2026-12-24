import asyncio
import logging
import time
from typing import Any

from fastapi import WebSocket

logger = logging.getLogger(__name__)


class ConnectionManager:
    # Connection limits to prevent DoS
    MAX_CONNECTIONS_PER_USER = 3
    MAX_CONNECTIONS_PER_GAME = 50
    MAX_TOTAL_CONNECTIONS = 500

    # Heartbeat settings
    PING_INTERVAL = 30  # seconds between pings
    PONG_TIMEOUT = 60  # seconds without a pong before closing

    def __init__(self):
        self._connections: dict[str, dict[str, WebSocket]] = {}
        self._heartbeat_tasks: dict[str, asyncio.Task] = {}
        self._last_pong: dict[str, float] = {}

    @staticmethod
    def _key(game_id: str, user_id: str) -> str:
        return f"{game_id}:{user_id}"

    def _count_user_connections(self, user_id: str) -> int:
        """Count total connections for a user across all games."""
        count = 0
        for game_connections in self._connections.values():
            if user_id in game_connections:
                count += 1
        return count

    def _count_game_connections(self, game_id: str) -> int:
        """Count total connections for a game."""
        if game_id not in self._connections:
            return 0
        return len(self._connections[game_id])

    def _count_total_connections(self) -> int:
        """Count total connections across all games."""
        return sum(len(c) for c in self._connections.values())

    async def connect(self, websocket: WebSocket, game_id: str, user_id: str) -> bool:
        """Accept and register a connection. Returns False if rejected."""
        if not await self._check_limits(websocket, game_id, user_id):
            return False
        await websocket.accept()
        return await self.register(websocket, game_id, user_id)

    async def _check_limits(
        self, websocket: WebSocket, game_id: str, user_id: str
    ) -> bool:
        if self._count_total_connections() >= self.MAX_TOTAL_CONNECTIONS:
            await websocket.close(code=4008, reason="Server at capacity")
            return False
        if self._count_user_connections(user_id) >= self.MAX_CONNECTIONS_PER_USER:
            await websocket.close(code=4008, reason="Too many connections for user")
            return False
        if self._count_game_connections(game_id) >= self.MAX_CONNECTIONS_PER_GAME:
            await websocket.close(code=4008, reason="Game at capacity")
            return False
        return True

    async def register(self, websocket: WebSocket, game_id: str, user_id: str) -> bool:
        """Register an already-accepted WebSocket for a game/user."""
        if not await self._check_limits(websocket, game_id, user_id):
            return False

        key = self._key(game_id, user_id)
        # Replace a stale socket for the same (game, user) instead of leaking it.
        previous = self._connections.get(game_id, {}).get(user_id)
        if previous is not None and previous is not websocket:
            self._stop_heartbeat(game_id, user_id)
            try:
                await previous.close(code=4008, reason="Replaced by new connection")
            except (RuntimeError, ConnectionError):
                pass

        if game_id not in self._connections:
            self._connections[game_id] = {}
        self._connections[game_id][user_id] = websocket
        self._start_heartbeat(game_id, user_id, websocket)
        self._last_pong[key] = time.monotonic()
        return True

    def record_pong(self, game_id: str, user_id: str) -> None:
        """Update the last-pong timestamp when the client answers a ping."""
        key = self._key(game_id, user_id)
        if key in self._last_pong and key in self._heartbeat_tasks:
            self._last_pong[key] = time.monotonic()

    def _start_heartbeat(
        self, game_id: str, user_id: str, websocket: WebSocket
    ) -> None:
        """Send periodic pings and close sockets that stop answering pongs."""
        key = self._key(game_id, user_id)

        async def heartbeat():
            try:
                while True:
                    await asyncio.sleep(self.PING_INTERVAL)
                    if (
                        game_id not in self._connections
                        or self._connections[game_id].get(user_id) is not websocket
                    ):
                        break

                    now = time.monotonic()
                    if now - self._last_pong.get(key, now) > self.PONG_TIMEOUT:
                        await websocket.close(code=4009, reason="Heartbeat timeout")
                        break

                    try:
                        await websocket.send_json({"event": "ping"})
                    except (asyncio.CancelledError, ConnectionError, RuntimeError) as e:
                        logger.debug("WebSocket ping error: %s", e)
                        break
            except asyncio.CancelledError:
                pass
            except (ConnectionError, RuntimeError) as e:
                logger.debug("Heartbeat task error: %s", e)

        self._stop_heartbeat(game_id, user_id)
        self._heartbeat_tasks[key] = asyncio.create_task(heartbeat())

    def _stop_heartbeat(self, game_id: str, user_id: str) -> None:
        """Stop the heartbeat task for a connection."""
        key = self._key(game_id, user_id)
        task = self._heartbeat_tasks.pop(key, None)
        if task is not None:
            task.cancel()
        self._last_pong.pop(key, None)

    def disconnect(self, game_id: str, user_id: str) -> None:
        self._stop_heartbeat(game_id, user_id)
        if game_id in self._connections:
            self._connections[game_id].pop(user_id, None)
            if not self._connections[game_id]:
                del self._connections[game_id]

    async def send_to_game(self, game_id: str, event: str, data: Any) -> None:
        if game_id not in self._connections:
            return
        message = {"event": event, "data": data}
        disconnected = []
        for user_id, ws in list(self._connections[game_id].items()):
            try:
                await ws.send_json(message)
            except (RuntimeError, ConnectionError) as e:
                logger.debug("Failed to send to user %s: %s", user_id, e)
                disconnected.append(user_id)
        for uid in disconnected:
            self.disconnect(game_id, uid)

    async def broadcast_to_game(self, game_id: str, event: str, data: Any) -> None:
        await self.send_to_game(game_id, event, data)

    def get_connected_users(self, game_id: str) -> list[str]:
        if game_id not in self._connections:
            return []
        return list(self._connections[game_id].keys())

    def get_stats(self) -> dict[str, int]:
        """Get connection statistics for monitoring."""
        return {
            "total_connections": self._count_total_connections(),
            "total_games": len(self._connections),
            "games": {
                game_id: len(users) for game_id, users in self._connections.items()
            },
        }


ws_manager = ConnectionManager()
