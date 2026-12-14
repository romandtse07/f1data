"""HTTP pieces every source shares: request timeout, client-side rate limiting, which errors to retry.

Named web, not http, so it can never shadow the standard library's http module.
"""
import threading
import time
from collections import deque
from collections.abc import Sequence

import requests

REQUEST_TIMEOUT_S = 120


def is_transient(exc: BaseException) -> bool:
    """True if retrying the same request later could succeed: network trouble, timeouts,
    server errors, or 429s that outlasted the in-process backoff.

    Everything else (bad data, a 4xx, e.g. OpenF1's too-much-data 422) fails the
    same way every time, so retrying only downloads it all again.
    """
    if isinstance(exc, (requests.ConnectionError, requests.Timeout, requests.exceptions.ChunkedEncodingError)):
        return True
    if isinstance(exc, requests.HTTPError) and exc.response is not None:
        return exc.response.status_code >= 500 or exc.response.status_code == 429
    return False


class RateLimiter:
    """Blocks until a request fits inside every (max_calls, per_seconds) limit."""

    def __init__(self, limits: Sequence[tuple[int, float]]):
        self._limits = limits
        self._horizon = max(per for _, per in limits)
        self._calls: deque[float] = deque()
        self._lock = threading.Lock()

    def acquire(self) -> None:
        with self._lock:
            while True:
                now = time.monotonic()
                while self._calls and now - self._calls[0] >= self._horizon:
                    self._calls.popleft()
                wait = 0.0
                for max_calls, per in self._limits:
                    recent = [t for t in self._calls if now - t < per]
                    if len(recent) >= max_calls:
                        # Room opens when the oldest call that keeps this window full ages out.
                        wait = max(wait, recent[-max_calls] + per - now)
                if wait <= 0:
                    self._calls.append(now)
                    return
                time.sleep(wait)
