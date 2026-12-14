"""FIA Formula One regulations: list the PDFs fia.com publishes, name them in the lake, download them.

Checked 2026-12-14: LIST_URL lists every F1 regulation PDF from the 2018 season on
(~230), grouped by season: "2027 Regulations", then "Archives" > "2026" > "Section A".
Each item has a link, a title and "Published on dd.mm.yy". That grouped list is whole
on every page. Below it sits a flat, paged list (?page=N, 30 a page) of the same
documents, tagged "2027 Regulations" or just "Archives", with no season; it's skipped.
A document can sit both in the current list and under Archives, so items are
de-duplicated by URL.

The PDFs carry no Last-Modified or ETag, and older file names have no date
(fia_formula_1_financial_regulations_iss.11.pdf), so the listing's publish date is the
one date every document has. Every lake name starts with it:

    fia/regulations/year=2026/2026-10-19_fia_2026_f1_regulations_-_section_b_sporting_-_iss_09_-_2026-10-01.pdf

year is the season the FIA files the document under, not the year it was published. A
document republished at the same URL with a new date gets a new name, so the earlier
copy stays next to it. Nothing here deletes or overwrites, so a withdrawn document stays too.

    for reg in list_regulations():
        download(reg, Path(root) / reg.lake_name)
"""
import logging
import re
from dataclasses import asdict, dataclass
from datetime import date, datetime
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urljoin, urlsplit

import requests

from f1data.fia import SOURCE
from f1data.web import REQUEST_TIMEOUT_S, RateLimiter

log = logging.getLogger(__name__)

LIST_URL = "https://www.fia.com/regulation/category/110"
HOST = "www.fia.com"
# fia.com publishes no limit. On 2026-12-14 one request every 2 s drew 429s after ~115 requests
# (~4 minutes), with no Retry-After, and the block outlasted the run: the IP was refused for
# browsing too. So: one request every 20 s, and the first refusal stops everything (FiaRefusedError).
REQUEST_INTERVAL_S = 20.0
RATE_LIMITS: tuple[tuple[int, float], ...] = ((1, REQUEST_INTERVAL_S),)
# Answers that mean fia.com is turning us away; never retried.
REFUSED_STATUS = {403, 429}
MIME_TYPE = "application/pdf"
# This document kind's folder under the source: fia/regulations/.
FOLDER = "regulations"

_session = requests.Session()
_session.headers["User-Agent"] = "f1data"
_limiter = RateLimiter(RATE_LIMITS)

_SEASON_HEADER = re.compile(r"(\d{4})(?: Regulations)?")
_HAS_YEAR = re.compile(r"\b(?:19|20)\d{2}\b")
_UNSAFE = re.compile(r"[^A-Za-z0-9._-]+")


class FiaRefusedError(Exception):
    """fia.com refused a request (429/403): stop, and leave it alone until the block lifts.

    Deliberately not a requests.HTTPError, so f1data.web.is_transient says no and nothing retries it.
    """


@dataclass(frozen=True)
class Regulation:
    season: int       # the season the FIA files it under
    published: date   # "Published on" in the listing
    title: str
    url: str

    @property
    def file_name(self) -> str:
        """<published>_<file name from the URL>: the same shape for every document, dated in its name or not."""
        name = _UNSAFE.sub("_", unquote(urlsplit(self.url).path.rsplit("/", 1)[-1]))
        return f"{self.published.isoformat()}_{name}"

    @property
    def lake_name(self) -> str:
        """fia/regulations/year=<season>/<file_name>."""
        return f"{lake_prefix()}year={self.season}/{self.file_name}"

    def matches(self, wanted: str) -> bool:
        """True if `wanted` names this document: its URL, the FIA's file name, or its file_name in the lake."""
        fia_name = unquote(urlsplit(self.url).path.rsplit("/", 1)[-1])
        wanted = wanted.strip()
        names = (self.url, unquote(self.url), fia_name, self.file_name)
        # Also unquoted, so a name or URL copied from a browser (%20 and the like) still matches.
        return wanted in names or unquote(wanted) in names

    def to_dict(self) -> dict:
        """JSON-safe, for passing between tasks."""
        return {**asdict(self), "published": self.published.isoformat()}

    @classmethod
    def from_dict(cls, d: dict) -> "Regulation":
        return cls(int(d["season"]), date.fromisoformat(d["published"]), d["title"], d["url"])


def lake_prefix() -> str:
    """"fia/regulations/": every regulation file sits under it."""
    return f"{SOURCE}/{FOLDER}/"


def missing(regs: list[Regulation], lake_names: list[str]) -> list[Regulation]:
    """The documents in `regs` that aren't in the lake yet, given the object names under lake_prefix().

    A document counts as there when an object with its file_name exists under any year=, so
    the FIA moving it to another season doesn't fetch it again.
    """
    have = {name.rsplit("/", 1)[-1] for name in lake_names}
    return [reg for reg in regs if reg.file_name not in have]


def list_regulations() -> list[Regulation]:
    """Every regulation PDF fia.com lists for Formula One, by season, then publish date."""
    with _get(LIST_URL) as resp:
        return parse_listing(resp.text)


def parse_listing(page: str) -> list[Regulation]:
    """The documents on one listing page. ValueError if it finds none, which means the layout changed."""
    parser = _ListingParser()
    parser.feed(page)
    parser.close()

    found: dict[str, Regulation] = {}
    for season, href, title, published in parser.items:
        url = urljoin(LIST_URL, href)
        if not _is_fia_pdf(url):
            log.warning("skipped %r (%s): not a PDF on %s", title, url, HOST)
            continue
        if season is None:
            raise ValueError(f"{title!r} ({url}) is not under a season heading; has the listing changed?")
        reg = Regulation(season, datetime.strptime(published, "%d.%m.%y").date(), title, url)
        first = found.setdefault(url, reg)
        # The current list comes before Archives, so the first sighting wins.
        if (first.season, first.published) != (reg.season, reg.published):
            log.warning("%s listed twice: %s/%s kept, %s/%s ignored",
                        url, first.season, first.published, reg.season, reg.published)
    if not found:
        raise ValueError(f"no regulation PDFs found on {LIST_URL}; has the listing changed?")
    # Two URLs with one file_name would share a lake object, and the second would never be fetched.
    by_name: dict[str, list[str]] = {}
    for reg in found.values():
        by_name.setdefault(reg.file_name, []).append(reg.url)
    clashes = {name: urls for name, urls in by_name.items() if len(urls) > 1}
    if clashes:
        raise ValueError(f"documents that would share a lake name: {clashes}; file_name needs to tell them apart")
    return sorted(found.values(), key=lambda r: (r.season, r.published, r.url))


def download(reg: Regulation, path: Path | str) -> Path:
    """Save the PDF at `path`. ValueError if fia.com redirects or sends something that isn't a PDF."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with _get(reg.url, stream=True) as resp, open(path, "wb") as f:
        f.writelines(resp.iter_content(chunk_size=1 << 20))
    with open(path, "rb") as f:
        if f.read(5) != b"%PDF-":
            raise ValueError(f"{reg.url} is not a PDF")
    log.info("downloaded %s (%.2f MB)", reg.url, path.stat().st_size / 1e6)
    return path


def _get(url: str, *, stream: bool = False) -> requests.Response:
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
        raise FiaRefusedError(f"fia.com answered {resp.status_code} for {url}; stopped, nothing retried")
    if not resp.ok:
        resp.close()
    resp.raise_for_status()
    return resp


def _is_fia_pdf(url: str) -> bool:
    parts = urlsplit(url)
    # Files sit under /system/files/ or /sites/default/files/; any PDF on the host will do.
    return parts.scheme == "https" and parts.netloc == HOST and parts.path.lower().endswith(".pdf")


class _ListingParser(HTMLParser):
    """Collects (season, href, title, published) for each <a download> item, under the latest season heading.

    Headings that aren't a season ("Archives", "Section A", "Sporting") leave the season as it was;
    a heading with a year in it that isn't a season heading raises ValueError, so documents are
    never filed under the wrong season. Items with a <div class="tag"> belong to the flat, paged list and are skipped.
    """

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.items: list[tuple[int | None, str, str, str]] = []
        self._season: int | None = None
        self._link: dict[str, str] | None = None
        self._field: str | None = None
        self._field_tag: str | None = None
        self._depth = 0
        self._text: list[str] = []

    def handle_starttag(self, tag, attrs):
        if self._field:
            # Inside a field: only track nesting, so a <span> in a title doesn't end it.
            if tag == self._field_tag:
                self._depth += 1
            return
        attrs = dict(attrs)
        classes = (attrs.get("class") or "").split()
        if tag == "div" and "view-grouping-header" in classes:
            self._start("header", tag)
        elif tag == "a" and "download" in attrs and attrs.get("href"):
            self._link = {"href": attrs["href"]}
        elif self._link is not None and tag == "div" and "tag" in classes:
            self._link["flat"] = "1"
        elif self._link is not None and tag == "div" and "title" in classes:
            self._start("title", tag)
        elif self._link is not None and tag == "span" and "date-display-single" in classes:
            self._start("published", tag)

    def handle_data(self, data):
        if self._field:
            self._text.append(data)

    def handle_endtag(self, tag):
        if self._field and tag == self._field_tag:
            self._depth -= 1
            if self._depth:
                return
            text = " ".join("".join(self._text).split())
            if self._field == "header":
                m = _SEASON_HEADER.fullmatch(text)
                if m:
                    self._season = int(m.group(1))
                elif _HAS_YEAR.search(text):
                    raise ValueError(f"heading {text!r} names a year but isn't a season heading; "
                                     "has the listing changed?")
            elif self._link is not None:
                self._link[self._field] = text
            self._field = None
        elif tag == "a" and self._link is not None:
            link, self._link = self._link, None
            if "title" in link and "published" in link and "flat" not in link:
                self.items.append((self._season, link["href"], link["title"], link["published"]))

    def _start(self, field: str, tag: str):
        self._field = field
        self._field_tag = tag
        self._depth = 1
        self._text = []
