"""Per-user webQUIK client storage."""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field

from .client import WebQuikClient

logger = logging.getLogger(__name__)


@dataclass
class SessionEntry:
    client: WebQuikClient
    created_at: float = field(default_factory=time.time)
    last_seen_at: float = field(default_factory=time.time)


class SessionStore:
    _REAP_INTERVAL_SEC = 60.0

    def __init__(self, *, idle_timeout_sec: float = 8 * 3600) -> None:
        self._entries: dict[str, SessionEntry] = {}
        self._lock = asyncio.Lock()
        self._idle_timeout_sec = idle_timeout_sec

    async def __aenter__(self) -> SessionStore:
        self._reaper = asyncio.create_task(self._reap_loop())
        return self

    async def __aexit__(self, *_exc: object) -> None:
        self._reaper.cancel()
        await asyncio.gather(*(self.remove(key) for key in list(self._entries)))

    async def _reap_loop(self) -> None:
        while True:
            await asyncio.sleep(self._REAP_INTERVAL_SEC)
            await self.close_idle()

    async def close_idle(self) -> None:
        """Закрывает сессии брокера, которыми давно не пользовались."""
        deadline = time.time() - self._idle_timeout_sec
        for key, entry in list(self._entries.items()):
            if entry.last_seen_at < deadline:
                logger.info("Closing idle webQUIK session")
                await self.remove(key)

    async def get(self, session_key: str) -> WebQuikClient | None:
        entry = self._entries.get(session_key)
        if entry is None:
            return None
        entry.last_seen_at = time.time()
        return entry.client

    async def replace(self, session_key: str, host: str) -> WebQuikClient:
        client = WebQuikClient(host=host)
        async with self._lock:
            old = self._entries.get(session_key)
            self._entries[session_key] = SessionEntry(client=client)
        if old is not None:
            try:
                await old.client.disconnect()
            except Exception:
                logger.debug("Failed to disconnect previous session %s", session_key, exc_info=True)
        return client

    async def remove(self, session_key: str) -> bool:
        async with self._lock:
            entry = self._entries.pop(session_key, None)
        if entry is None:
            return False
        try:
            await entry.client.disconnect()
        except Exception:
            logger.debug("Failed to disconnect session %s", session_key, exc_info=True)
        return True
