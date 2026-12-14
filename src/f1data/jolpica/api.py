"""GET Jolpica's Ergast-compatible API under a rate limit of its own (OpenF1's doesn't cover it).

Checked 2026-12-13: no key needed; at most 100 rows a request (paged with limit/offset).
Documented limits are 4 requests/s and 500/hour, "subject to change" and set to drop,
and a run of ~20 requests a second apart already drew a 429. So requests go out one
every RATE_LIMITS seconds, which stays under 500/hour across processes too, as long as
only one process calls Jolpica at a time (the Airflow DAG runs one season task at a time).
"""
import logging
import re
import time
from collections.abc import Iterator

import requests

from f1data.http import REQUEST_TIMEOUT_S, RateLimiter

log = logging.getLogger(__name__)

BASE_URL = "https://api.jolpi.ca/ergast/f1"
# Jolpica's cap on `limit`; asking for more still returns 100.
PAGE_LIMIT = 100
# One request every 8 s: ~450/hour. A single window, so it holds even though each process starts a fresh limiter.
RATE_LIMITS: tuple[tuple[int, float], ...] = ((1, 8.0),)
MAX_429_RETRIES = 5
# A longer Retry-After (e.g. the hourly limit is spent) is raised instead, for the caller to retry later.
MAX_429_WAIT_S = 900.0

_session = requests.Session()
# Jolpica sits behind Cloudflare; a named agent, as for MultiViewer.
_session.headers["User-Agent"] = "f1data"
_limiter = RateLimiter(RATE_LIMITS)

_PATH = re.compile(r"[a-z0-9_]+(/[a-z0-9_]+)*")


def _check_path(path: str) -> str:
    """The path back if it's plain segments like "2024/results"; ValueError otherwise."""
    if not _PATH.fullmatch(path):
        raise ValueError(f"not a Jolpica path: {path!r}")
    return path


def _retry_after_s(resp: requests.Response) -> float | None:
    try:
        return float(resp.headers["Retry-After"])
    except (KeyError, ValueError):
        return None


def get_page(path: str, offset: int = 0) -> dict:
    """The MRData object of one page of `path` (e.g. "2024/results"), PAGE_LIMIT rows from `offset`.

    Waits out 429s (up to MAX_429_WAIT_S each). Raises requests.HTTPError for anything
    else, including a 429 that asks for a longer wait (f1data.http.is_transient retries those),
    and ValueError on a redirect.
    """
    url = f"{BASE_URL}/{_check_path(path)}.json"
    params = {"limit": PAGE_LIMIT, "offset": offset}
    for attempt in range(MAX_429_RETRIES + 1):
        _limiter.acquire()
        resp = _session.get(url, params=params, timeout=REQUEST_TIMEOUT_S, allow_redirects=False)
        if resp.is_redirect:
            raise ValueError(f"Jolpica redirected {url} to {resp.headers.get('Location')!r}; not followed")
        if resp.status_code == 429 and attempt < MAX_429_RETRIES:
            delay = _retry_after_s(resp) or min(30 * 2 ** attempt, MAX_429_WAIT_S)
            if delay <= MAX_429_WAIT_S:
                log.warning("429 from Jolpica %s, retry %d/%d in %.0fs", path, attempt + 1, MAX_429_RETRIES, delay)
                time.sleep(delay)
                continue
        resp.raise_for_status()
        return resp.json()["MRData"]
    raise AssertionError("unreachable")


def iter_pages(path: str) -> Iterator[dict]:
    """Every page of `path`, in order. Pages split wherever the row count falls, even mid-race."""
    offset = 0
    while True:
        page = get_page(path, offset)
        yield page
        # MRData.limit is what Jolpica actually used, which can differ from what was asked.
        limit, total = int(page["limit"]), int(page["total"])
        offset += limit
        if limit <= 0 or offset >= total:
            return
