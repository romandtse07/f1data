"""The one way f1data talks to fia.com: a shared session, the pace, and stopping at the first refusal.

Every FIA document kind (regulations, season documents) goes through get() and download_pdf(),
so one process never has two clocks pacing fia.com. Across processes, the Airflow DAGs run every
task that requests fia.com in one pool with a single slot, and each such task waits its DAG's
interval before its request, so no two requests from any of them come closer than the shortest interval.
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
# browsing too. So: one request every 20 s, and the first refusal stops everything (FiaRefusedError).
REQUEST_INTERVAL_S = 20.0
RATE_LIMITS: tuple[tuple[int, float], ...] = ((1, REQUEST_INTERVAL_S),)
# Answers that mean fia.com is turning us away; never retried.
REFUSED_STATUS = {403, 429}
MIME_TYPE = "application/pdf"

_session = requests.Session()
_session.headers["User-Agent"] = "f1data"
_limiter = RateLimiter(RATE_LIMITS)

_UNSAFE = re.compile(r"[^A-Za-z0-9._-]+")


class FiaRefusedError(Exception):
    """fia.com refused a request (429/403): stop, and leave it alone until the block lifts.

    Deliberately not a requests.HTTPError, so f1data.web.is_transient says no and nothing retries it.
    """

    def __init__(self, url: str, status: int):
        super().__init__(f"fia.com answered {status} for {url}; stopped, nothing retried")
        self.url = url
        self.status = status


def get(url: str, *, stream: bool = False) -> requests.Response:
    """GET `url` at the RATE_LIMITS pace.

    FiaRefusedError on a 429 or 403, at once: no waiting it out, no retry. ValueError on a
    redirect; requests.HTTPError for anything else.
    """
    _limiter.acquire()
    resp = _session.get(url, timeout=REQUEST_TIMEOUT_S, stream=stream, allow_redirects=False)
    if resp.is_redirect:
        resp.close()
        raise ValueError(f"fia.com redirected {url} to {resp.headers.get('Location')!r}; not followed")
    if resp.status_code in REFUSED_STATUS:
        resp.close()
        raise FiaRefusedError(url, resp.status_code)
    if not resp.ok:
        resp.close()
    resp.raise_for_status()
    return resp


def download_pdf(url: str, path: Path | str) -> Path:
    """Save the PDF at `url` to `path`. ValueError if fia.com redirects or sends something that isn't a PDF."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with get(url, stream=True) as resp, open(path, "wb") as f:
        f.writelines(resp.iter_content(chunk_size=1 << 20))
    with open(path, "rb") as f:
        if f.read(5) != b"%PDF-":
            raise ValueError(f"{url} is not a PDF")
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
