"""Event bus. Every event goes to an in-process ring buffer (dashboard WebSocket + /api/events polling) and, when
Redis is reachable, to the Redis channel `firm:events`. Prices are also kept in the Redis hash `firm:ltp`, so other
processes (Telegram bot, future workers) see the same market data."""
from __future__ import annotations

import itertools
import json
import logging
import threading
from collections import deque
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

log = logging.getLogger("firm.bus")
CHANNEL = "firm:events"
LTP_KEY = "firm:ltp"


class EventBus:
    def __init__(self, redis_client: Any = None, maxlen: int = 2000):
        self.redis = redis_client
        self.buf: deque[dict[str, Any]] = deque(maxlen=maxlen)
        self.ids = itertools.count(1)
        self.lock = threading.Lock()
        self.listeners: list[Callable[[dict[str, Any]], None]] = []

    @classmethod
    def connect(cls, url: str | None) -> EventBus:
        if not url:
            return cls()
        try:
            import redis
            r = redis.Redis.from_url(url, socket_connect_timeout=1, socket_timeout=2)
            r.ping()
            return cls(r)
        except Exception as e:                                      # noqa: BLE001 - Redis is optional in dev
            log.warning("Redis not reachable (%s); using the in-process bus only", e)
            return cls()

    def publish(self, kind: str, data: dict[str, Any] | None = None, agent_id: str = "") -> dict[str, Any]:
        with self.lock:
            ev = {"id": next(self.ids), "ts": datetime.now(UTC).isoformat(), "kind": kind, "agent_id": agent_id,
                  "data": data or {}}
            self.buf.append(ev)
        for fn in list(self.listeners):
            try:
                fn(ev)
            except Exception:                                       # noqa: BLE001 - a bad listener must not stop trading
                log.exception("bus listener failed")
        if self.redis is not None:
            try:
                self.redis.publish(CHANNEL, json.dumps(ev, default=str))
            except Exception as e:                                  # noqa: BLE001
                log.warning("redis publish failed: %s", e)
        return ev

    def set_prices(self, prices: dict[str, float]) -> None:
        if self.redis is not None and prices:
            try:
                self.redis.hset(LTP_KEY, mapping={k: str(v) for k, v in prices.items()})
            except Exception as e:                                  # noqa: BLE001
                log.warning("redis hset failed: %s", e)

    def since(self, after: int = 0, limit: int = 200) -> list[dict[str, Any]]:
        with self.lock:
            return [e for e in self.buf if e["id"] > after][-limit:]
