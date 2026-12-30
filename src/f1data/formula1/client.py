"""GET a formula1.com page, one at a time and unhurried."""
import logging
from urllib.parse import urlsplit

import requests

from f1data.web import REQUEST_TIMEOUT_S, RateLimiter

log = logging.getLogger(__name__)

HOST = "www.formula1.com"
# Per process. The DAG runs one fetch task at a time.
RATE_LIMITS: tuple[tuple[int, float], ...] = ((1, 2.0),)

_session = requests.Session()
_session.headers["User-Agent"] = "f1data"
_limiter = RateLimiter(RATE_LIMITS)


def get_page(url: str) -> str | None:
    """The HTML at a formula1.com URL; None on a 404.

    requests.HTTPError for any other failure, ValueError for a URL or an answer that isn't a
    formula1.com page: links come from pages, and nothing else is fetched on their say-so.
    """
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.hostname != HOST:
        raise ValueError(f"not a formula1.com URL: {url!r}")
    _limiter.acquire()
    resp = _session.get(url, timeout=REQUEST_TIMEOUT_S, allow_redirects=False)
    if resp.is_redirect:
        raise ValueError(f"formula1.com redirected {url} to {resp.headers.get('Location')!r}; not followed")
    if resp.status_code == 404:
        log.info("formula1.com 404 at %s", url)
        return None
    resp.raise_for_status()
    if not resp.headers.get("Content-Type", "").startswith("text/html"):
        raise ValueError(f"{url} sent {resp.headers.get('Content-Type')!r}, not HTML")
    resp.encoding = "utf-8"
    return resp.text
