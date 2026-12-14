import logging
import threading
import time
from collections import deque
from collections.abc import Iterator, Sequence
from datetime import datetime, timedelta, timezone
from typing import Literal, TypeAlias
from urllib.parse import quote

import requests

log = logging.getLogger(__name__)

# Name of this source in the lake (root folder) and in BigQuery (bronze_openf1).
SOURCE = "openf1"
BASE_URL = "https://api.openf1.org"
API_VERSION = "v1"
REQUEST_TIMEOUT_S = 120

# OpenF1 free tier: (max requests, per seconds). Every window must have room before a request goes out.
RATE_LIMITS: tuple[tuple[int, float], ...] = ((3, 1.0), (30, 60.0))
MAX_429_RETRIES = 5
# Smallest window a "too much data" 422 is split down to before giving up.
MIN_WINDOW = timedelta(minutes=1)

#for incremental, reload per session
DimEndpoint: TypeAlias = Literal[
    "championship_drivers",
    "championship_teams",
    "drivers",
    "laps",
    "meetings",
    "overtakes",
    "pit",
    "position",
    "race_control",
    "sessions",
    "session_result",
    "starting_grid",
    "stints",
    "team_radio",
    "weather",
]

#these should be filtered by session and time, expected to be large and these will use csv format
FactEndpoint: TypeAlias = Literal["car_data", "location", "intervals"]

Op: TypeAlias = Literal[">", ">=", "<", "<="]
Filter: TypeAlias = tuple[str, Op, datetime | int | float | str]


class TooMuchDataError(Exception):
    """OpenF1 refused the query as too large (HTTP 422). Narrow the filters and retry."""


def is_transient(exc: BaseException) -> bool:
    """True if retrying the same request later could succeed: network trouble, timeouts,
    OpenF1 server errors, or 429s that outlasted the in-process backoff.

    Everything else (bad data, a 4xx, a too-much-data 422 at MIN_WINDOW) fails the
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


_session = requests.Session()
_limiter = RateLimiter(RATE_LIMITS)


def _format_value(value: datetime | int | float | str) -> str:
    if isinstance(value, datetime):
        # OpenF1 compares in UTC; send naive ISO so no "+00:00" ends up in the URL.
        if value.tzinfo is not None:
            value = value.astimezone(timezone.utc).replace(tzinfo=None)
        value = value.isoformat()
    return quote(str(value), safe=":")


def _filter_query(filters: Sequence[Filter]) -> str:
    # Built by hand: requests would encode ">=" in the key, which OpenF1 rejects.
    return "&".join(f"{field}{op}{_format_value(value)}" for field, op, value in filters)


def _detail(resp: requests.Response) -> str:
    try:
        return str(resp.json().get("detail", ""))
    except (ValueError, AttributeError):
        return ""


def _retry_after_s(resp: requests.Response) -> float | None:
    try:
        return float(resp.headers["Retry-After"])
    except (KeyError, ValueError):
        return None


def get_openf1(
        endpoint: FactEndpoint | DimEndpoint,
        *,
        version: str = API_VERSION,
        filters: Sequence[Filter] = (),
        **params,
    ) -> requests.Response | None:
    """GET an OpenF1 endpoint under the shared rate limit.

    `params` are equality filters (session_key=9158, csv="true"). `filters` are
    comparisons, e.g. [("date", ">=", start), ("date", "<", end)].

    Returns None when OpenF1 has no rows for the query (its 404 "No results found.").
    Retries 429s with backoff, raises TooMuchDataError on a "too much data" 422,
    and raises requests.HTTPError for anything else.
    """
    url = f"{BASE_URL}/{version}/{endpoint}"
    if filters:
        url += "?" + _filter_query(filters)

    for attempt in range(MAX_429_RETRIES + 1):
        _limiter.acquire()
        resp = _session.get(url, params=params, timeout=REQUEST_TIMEOUT_S)

        if resp.status_code == 429 and attempt < MAX_429_RETRIES:
            delay = _retry_after_s(resp) or min(5 * 2 ** attempt, 60)
            log.warning("429 from OpenF1 %s, retry %d/%d in %.0fs", endpoint, attempt + 1, MAX_429_RETRIES, delay)
            time.sleep(delay)
            continue
        if resp.status_code == 422 and "too much data" in _detail(resp).lower():
            raise TooMuchDataError(resp.url)
        if resp.status_code == 404 and "no results" in _detail(resp).lower():
            return None
        resp.raise_for_status()
        return resp

    raise AssertionError("unreachable")


def get_openf1_fct(endpoint: FactEndpoint, session_key: int, *, filters: Sequence[Filter] = (), **params):
    return get_openf1(endpoint, session_key=session_key, csv="true", filters=filters, **params)


def get_openf1_dim(endpoint: DimEndpoint, **params):
    return get_openf1(endpoint, **params)


def iter_openf1_fct(
        endpoint: FactEndpoint,
        session_key: int,
        start: datetime,
        end: datetime,
        *,
        window: timedelta = timedelta(minutes=30),
        **params,
    ) -> Iterator[requests.Response]:
    """Yield CSV responses covering [start, end) in half-open time windows, oldest first.

    Windows with no data are skipped. A window OpenF1 rejects as too large is split
    in half, down to MIN_WINDOW, before the TooMuchDataError is re-raised.
    """
    cursor = start
    while cursor < end:
        stop = min(cursor + window, end)
        yield from _fetch_window(endpoint, session_key, cursor, stop, params)
        cursor = stop


def _fetch_window(
        endpoint: FactEndpoint, session_key: int, start: datetime, end: datetime, params: dict
    ) -> Iterator[requests.Response]:
    try:
        resp = get_openf1_fct(endpoint, session_key, filters=[("date", ">=", start), ("date", "<", end)], **params)
    except TooMuchDataError:
        if end - start <= MIN_WINDOW:
            raise
        mid = start + (end - start) / 2
        log.info("422 too much data for %s %s..%s, splitting at %s", endpoint, start, end, mid)
        yield from _fetch_window(endpoint, session_key, start, mid, params)
        yield from _fetch_window(endpoint, session_key, mid, end, params)
        return
    if resp is not None:
        yield resp
