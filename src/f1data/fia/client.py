"""The one way f1data talks to fia.com: a shared session, the pace, and stopping at the first refusal.

Every FIA document kind (regulations, season documents) goes through get() and download_pdf(),
so one process never has two clocks pacing fia.com. Across processes, the Airflow DAGs run every
task that requests fia.com in one pool with a single slot, and each such task waits the same pace
before its request (airflow/include/fia_refusals.py, adjustable there with an Airflow Variable).
"""
import logging
import re
from pathlib import Path
from urllib.parse import unquote, urlsplit

import requests

from f1data.web import REQUEST_TIMEOUT_S, RateLimiter

log = logging.getLogger(__name__)

HOST = "www.fia.com"
# fia.com publishes no limit. On 2026-12-14 one request every 2 s drew 429s after ~115 requests
# (~4 minutes), with no Retry-After, and the block outlasted the run: the IP was refused for
# browsing too. So: a pace well under that (the user's choice), shared by every FIA document kind,
# and the first refusal stops everything (FiaRefusedError).
REQUEST_INTERVAL_S = 7.0
RATE_LIMITS: tuple[tuple[int, float], ...] = ((1, REQUEST_INTERVAL_S),)
# The only answers besides a 2xx that aren't taken as fia.com turning us away: that one document is
# gone, which says nothing about being blocked, so it fails its own task and stops nothing else.
NOT_FOUND_STATUS = {404, 410}
MIME_TYPE = "application/pdf"

_session = requests.Session()
_session.headers["User-Agent"] = "f1data"
_limiter = RateLimiter(RATE_LIMITS)

_UNSAFE = re.compile(r"[^A-Za-z0-9._-]+")


class FiaRefusedError(Exception):
    """fia.com refused a request, or answered in a way that may mean it is: stop, and leave it alone until the block lifts.

    That is any answer but a 2xx, 404 or 410 (a 403 or 429, a 5xx, a redirect), or a 2xx that isn't
    what was asked for (a page that isn't HTML, a file that isn't a PDF), since a block can come as
    an error page served with any status.
    Deliberately not a requests.HTTPError, so f1data.web.is_transient says no and nothing retries it.
    """

    def __init__(self, url: str, status: int, reason: str = ""):
        detail = f" ({reason})" if reason else ""
        super().__init__(f"fia.com answered {status} for {url}{detail}; stopped, nothing retried")
        self.url = url
        self.status = status
        self.reason = reason


def get(url: str, *, stream: bool = False) -> requests.Response:
    """GET `url` at the RATE_LIMITS pace; redirects aren't followed.

    requests.HTTPError on a 404 or 410. FiaRefusedError on any other answer that isn't a 2xx, at
    once: no waiting it out, no retry.
    """
    _limiter.acquire()
    resp = _session.get(url, timeout=REQUEST_TIMEOUT_S, stream=stream, allow_redirects=False)
    if resp.status_code in NOT_FOUND_STATUS:
        resp.close()
        resp.raise_for_status()
    if not 200 <= resp.status_code < 300:
        reason = f"redirected to {resp.headers.get('Location')!r}" if resp.is_redirect else ""
        resp.close()
        raise FiaRefusedError(url, resp.status_code, reason)
    return resp


def get_page(url: str) -> str:
    """The HTML page at `url`, as get() fetches it. FiaRefusedError if what comes back isn't HTML."""
    with get(url) as resp:
        content_type = resp.headers.get("Content-Type", "")
        if not content_type.startswith("text/html"):
            raise FiaRefusedError(url, resp.status_code, f"sent {content_type or 'no Content-Type'}, not HTML")
        return resp.text


def download_pdf(url: str, path: Path | str) -> Path:
    """Save the PDF at `url` to `path`, as get() fetches it. FiaRefusedError if what comes back isn't a PDF."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with get(url, stream=True) as resp, open(path, "wb") as f:
        f.writelines(resp.iter_content(chunk_size=1 << 20))
        status = resp.status_code
    with open(path, "rb") as f:
        if f.read(5) != b"%PDF-":
            raise FiaRefusedError(url, status, "not a PDF")
    log.info("downloaded %s (%.2f MB)", url, path.stat().st_size / 1e6)
    return path


def fia_file_name(url: str) -> str:
    """The file name at the end of `url`, unquoted, as the FIA spells it."""
    return unquote(urlsplit(url).path.rsplit("/", 1)[-1])


def safe_file_name(url: str) -> str:
    """fia_file_name with anything but letters, digits, '.', '_' and '-' replaced by '_'."""
    return _UNSAFE.sub("_", fia_file_name(url))


def is_fia_pdf(url: str) -> bool:
    parts = urlsplit(url)
    # Files sit under /system/files/ or /sites/default/files/; any PDF on the host will do.
    return parts.scheme == "https" and parts.netloc == HOST and parts.path.lower().endswith(".pdf")
