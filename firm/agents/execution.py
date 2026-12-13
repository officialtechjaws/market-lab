"""Execution agent: the ONLY component that calls the broker. Rate-limited, retries transient failures with
exponential backoff, never places the same client_id twice (the paper broker and our orders table both dedupe)."""
from __future__ import annotations

import time
from collections.abc import Callable

from firm.broker.base import Broker, BrokerError, BrokerOrder, OrderRequest, TransientBrokerError
from firm.broker.ratelimit import RateLimiter


class ExecutionAgent:
    id = "EXECUTION"

    def __init__(self, broker: Broker, limiter: RateLimiter | None = None, retries: int = 3, backoff: float = 0.5,
                 sleep: Callable[[float], None] = time.sleep):
        self.broker = broker
        self.limiter = limiter or RateLimiter([(10, 1.0), (200, 60.0)])   # SEBI retail threshold: <= 10 orders/s
        self.retries, self.backoff, self.sleep = retries, backoff, sleep

    def submit(self, req: OrderRequest) -> tuple[BrokerOrder | None, int, str]:
        """Returns (order or None, attempts, error message)."""
        err = ""
        for attempt in range(1, self.retries + 2):
            try:
                self.limiter.acquire()
                return self.broker.place_order(req), attempt, ""
            except TransientBrokerError as e:
                err = str(e)
                if attempt <= self.retries:
                    self.sleep(self.backoff * 2 ** (attempt - 1))
            except (BrokerError, ValueError, TimeoutError) as e:
                return None, attempt, str(e)
            except Exception as e:                                  # noqa: BLE001 - never retried: state unknown
                return None, attempt, f"unexpected {type(e).__name__}: {e} (check the broker's order book)"
        return None, self.retries + 1, f"gave up after {self.retries + 1} attempts: {err}"

    def cancel(self, order_id: str) -> tuple[BrokerOrder | None, str]:
        for attempt in range(self.retries + 1):
            try:
                self.limiter.acquire()
                return self.broker.cancel_order(order_id), ""
            except TransientBrokerError as e:
                if attempt == self.retries:
                    return None, str(e)
                self.sleep(self.backoff * 2 ** attempt)
            except BrokerError as e:
                return None, str(e)
            except Exception as e:                                  # noqa: BLE001
                return None, f"unexpected {type(e).__name__}: {e}"
        return None, "cancel failed"
