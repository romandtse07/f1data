"""GET MultiViewer's API under a gentle rate limit of its own (OpenF1's limit doesn't cover it)."""
import logging
from urllib.parse import urlparse

import requests

from f1data.http import REQUEST_TIMEOUT_S, RateLimiter

log = logging.getLogger(__name__)

HOST = "api.multiviewer.app"
# Per process. Airflow also caps how many fetch tasks run at once.
RATE_LIMITS: tuple[tuple[int, float], ...] = ((2, 1.0), (60, 60.0))

_session = requests.Session()
# Cloudflare in front of MultiViewer answers requests' default user agent with a 403 challenge.
_session.headers["User-Agent"] = "f1data"
_limiter = RateLimiter(RATE_LIMITS)


def check_url(url: str) -> str:
    """The URL back if it's an https MultiViewer URL; ValueError otherwise.

    URLs come from data (OpenF1 records), and nothing else should be fetched on their say-so.
    """
    parsed = urlparse(url)
    if parsed.scheme != "https" or parsed.hostname != HOST:
        raise ValueError(f"not a MultiViewer URL: {url!r}")
    return url


def get_json(url: str) -> dict | None:
    """The JSON at a MultiViewer URL; None on a 404 (e.g. "Circuit not found").

    Raises requests.HTTPError for any other failure (f1data.http.is_transient sorts out which to retry),
    and ValueError on a redirect: following one would fetch a URL check_url never saw.
    """
    _limiter.acquire()
    resp = _session.get(check_url(url), timeout=REQUEST_TIMEOUT_S, allow_redirects=False)
    if resp.is_redirect:
        raise ValueError(f"MultiViewer redirected {url} to {resp.headers.get('Location')!r}; not followed")
    if resp.status_code == 404:
        log.info("MultiViewer 404 at %s", url)
        return None
    resp.raise_for_status()
    return resp.json()
