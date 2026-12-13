"""Thread-safe sliding-window rate limiter. Several windows at once (e.g. 10/s AND 200/min), matching broker API
limits and the SEBI retail-algo order-rate threshold (orders above ~10/s need exchange registration)."""
from __future__ import annotations

import threading
import time
from collections import deque
from collections.abc import Callable


class RateLimiter:
    def __init__(self, limits: list[tuple[int, float]], clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep):
        if not limits:
            raise ValueError("at least one (count, seconds) limit")
        self.limits = [(int(n), float(w)) for n, w in limits]
        self.events: deque[float] = deque()
        self.lock = threading.Lock()
        self.clock, self.sleep = clock, sleep

    def _wait_time(self, now: float) -> float:
        longest = max(w for _, w in self.limits)
        while self.events and now - self.events[0] >= longest:
            self.events.popleft()
        wait = 0.0
        for n, w in self.limits:
            recent = [t for t in self.events if now - t < w]
            if len(recent) >= n:
                wait = max(wait, w - (now - recent[-n]))
        return wait

    def try_acquire(self) -> bool:
        with self.lock:
            now = self.clock()
            if self._wait_time(now) > 0:
                return False
            self.events.append(now)
            return True

    def acquire(self, timeout: float = 30.0) -> None:
        deadline = self.clock() + timeout
        while True:
            with self.lock:
                now = self.clock()
                wait = self._wait_time(now)
                if wait <= 0:
                    self.events.append(now)
                    return
            if now + wait > deadline:
                raise TimeoutError("rate limit: would wait past the timeout")
            self.sleep(wait)
