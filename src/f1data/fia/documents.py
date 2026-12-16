"""FIA Formula One season documents (stewards' decisions, summonses, notes...): list them, name them in the lake, download them.

Checked 2026-12-15 against SEASON_URL (saved in tests/fia/fixtures/season-2026-2072.html):
- an "Event" dropdown names every event of the season, each with its own page
  (.../season/season-2026-2072/event/Abu%20Dhabi%20Grand%20Prix);
- the document list shows one event open (<div class="event-title active">, the latest one)
  with all its PDFs, and every other event as a closed heading with no documents;
- each PDF has a title and "Published on dd.mm.yy HH:MM CET" (or CEST).

So one season page gives the latest event's documents only, and an event's own page gives that
event's (checked 2026-12-16 on Abu Dhabi's, saved in tests/fia/fixtures/event-2026-abu-dhabi-grand-prix.html:
the same rows; there the dropdowns' links change shape, and the event's own option links back to the
season page). The FIA's file names aren't always right ("2026_abu_dhai_grand_prix")
and are kept as they are. Publish times are read as Paris local time (Europe/Paris), whatever the
label says, so a summer time labelled "CET" still gets +02:00. The label is only read where the
clock can't say: the hour that happens twice when the clocks go back, and the hour skipped when
they go forward (02:30 CET that day is read as +01:00, so stored as 03:30 CEST, a time that
exists). Every lake name starts with the publish time, in Paris time:

    fia/documents/year=2026/event=abu_dhabi_grand_prix/2026-12-12T0915_doc_67_-_2026_abu_dhai_grand_prix_-_decision_-_mclaren_right_of_review_document_62.pdf

year is the season the page belongs to. Nothing here deletes or overwrites, so a withdrawn
document stays; one republished at the same URL with a new time gets a new name next to it.

    page = list_page(find_event(list_page(SEASON_URL), "Abu Dhabi Grand Prix").url)   # or just list_page(SEASON_URL)
    for doc in published_between(page.documents, paris_time("2026-12-05"), paris_time("2026-12-06", end=True)):
        download(doc, Path(root) / doc.lake_name)
"""
import logging
import re
import unicodedata
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urljoin, urlsplit
from zoneinfo import ZoneInfo

from f1data.fia import SOURCE
from f1data.fia.client import HOST, download_pdf, get_page, is_fia_pdf, safe_file_name

log = logging.getLogger(__name__)

# The season pages' ids can't be derived from the year, so the season is picked by its page URL.
SEASON_URL = "https://www.fia.com/documents/championships/fia-formula-one-world-championship-14/season/season-2026-2072"
# This document kind's folder under the source: fia/documents/.
FOLDER = "documents"

# Publish times are Paris wall-clock times. The labels the page puts after them, and their offsets,
# used only where the wall clock alone can't say: the hour repeated in October, the one skipped in March.
PARIS = ZoneInfo("Europe/Paris")
LABEL_OFFSET = {"CET": timedelta(hours=1), "CEST": timedelta(hours=2)}

# A season page, or one event's page under it.
_PAGE_PATH = re.compile(r"/documents/championships/fia-formula-one-world-championship-\d+"
                        r"/season/season-(\d{4})-\d+(?:/event/([^/]+))?/?")
# An event link in the "Event" dropdown. Other dropdowns' links can also hold /event/ (on an event
# page: .../event/<name>/season/<another season>, /documents/season/<season>/event/<name>), so only this shape counts.
_EVENT_LINK = re.compile(r"/documents/championships/fia-formula-one-world-championship-\d+"
                         r"/season/season-(\d{4})-\d+/event/[^/]+/?")
_PUBLISHED = re.compile(r"Published on (\d\d\.\d\d\.\d\d \d\d:\d\d) ([A-Z]+)")
_NOT_SLUG = re.compile(r"[^a-z0-9]+")
# What paris_time takes: a date, or a date and time to the minute (seconds and an offset allowed).
_DATE = re.compile(r"\d{4}-\d\d-\d\d")
_TIME = re.compile(r"\d{4}-\d\d-\d\d[T ]\d\d:\d\d(?::\d\d(?:\.\d+)?)?(?:Z|[+-]\d\d:\d\d)?")


@dataclass(frozen=True)
class Event:
    name: str   # as the dropdown shows it: "São Paulo Grand Prix"
    url: str    # the event's own document page

    @property
    def slug(self) -> str:
        return event_slug(self.name)


@dataclass(frozen=True)
class Document:
    season: int
    event: str           # the event's name, as listed
    published: datetime  # "Published on", as Europe/Paris time
    title: str
    url: str

    @property
    def file_name(self) -> str:
        """<published as YYYY-MM-DDTHHMM>_<file name from the URL>."""
        return f"{self.published:%Y-%m-%dT%H%M}_{safe_file_name(self.url)}"

    @property
    def lake_name(self) -> str:
        """fia/documents/year=<season>/event=<event slug>/<file_name>."""
        return f"{lake_prefix()}year={self.season}/event={event_slug(self.event)}/{self.file_name}"

    def to_dict(self) -> dict:
        """JSON-safe, for passing between tasks."""
        return {**asdict(self), "published": self.published.isoformat()}

    @classmethod
    def from_dict(cls, d: dict) -> "Document":
        # Back to Europe/Paris, so it equals the parsed one, the repeated October hour included.
        published = datetime.fromisoformat(d["published"]).astimezone(PARIS)
        return cls(int(d["season"]), d["event"], published, d["title"], d["url"])


@dataclass(frozen=True)
class DocumentsPage:
    season: int
    event: str | None          # the event a page of one event is for; None for the season page
    events: list[Event]        # every event in the dropdown, as listed
    documents: list[Document]  # the documents shown, newest first


def lake_prefix() -> str:
    """"fia/documents/": every season document sits under it."""
    return f"{SOURCE}/{FOLDER}/"


def event_slug(name: str) -> str:
    """"sao_paulo_grand_prix" from "São Paulo Grand Prix": ASCII, lower case, '_' between words."""
    ascii_name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    slug = _NOT_SLUG.sub("_", ascii_name.lower()).strip("_")
    if not slug:
        raise ValueError(f"no slug for event {name!r}")
    return slug


def missing(docs: list[Document], lake_names: list[str]) -> list[Document]:
    """The documents in `docs` that aren't in the lake yet, given the object names under lake_prefix().

    A document counts as there when an object with its file_name exists anywhere under the
    prefix, so the FIA renaming an event or moving it to another season doesn't fetch it again.
    """
    have = {name.rsplit("/", 1)[-1] for name in lake_names}
    return [doc for doc in docs if doc.file_name not in have]


def page_of(url: str) -> tuple[int, str | None]:
    """(season, event name or None) of an F1 season documents page on fia.com, or of one event's page
    under it, from its URL. ValueError for any other URL."""
    parts = urlsplit(url)
    m = _PAGE_PATH.fullmatch(parts.path)
    if parts.scheme != "https" or parts.netloc != HOST or parts.query or parts.fragment or not m:
        raise ValueError(f"not an F1 season or event documents page on {HOST}: {url!r} (like {SEASON_URL})")
    return int(m.group(1)), unquote(m.group(2)) if m.group(2) else None


def season_of(url: str) -> int:
    """The season of an F1 season or event documents page, from its URL. ValueError for any other URL."""
    return page_of(url)[0]


def find_event(page: DocumentsPage, name: str) -> Event:
    """The event `name` in a page's dropdown, spelled as listed. ValueError, naming them all, if it isn't one.

    Pick an event page from here rather than building its URL: an unknown name sent to fia.com
    may come back as a redirect, which counts as a refusal (f1data.fia.client).
    """
    for event in page.events:
        if event.name == name.strip():
            return event
    raise ValueError(f"no event {name.strip()!r} in season {page.season}; the events are: "
                     + ", ".join(e.name for e in page.events))


def list_page(url: str = SEASON_URL) -> DocumentsPage:
    """The events and shown documents of a season or event page. One request, after checking the URL."""
    page_of(url)
    return parse_page(get_page(url), url)


def paris_time(text: str, *, end: bool = False) -> datetime:
    """A time as the page shows them, for picking documents by publish time: "2026-12-05" or "2026-12-05 14:30"
    ("T" for the space, seconds and an offset allowed). Without an offset it is Europe/Paris wall-clock time.

    A bare date is its first instant, or with end=True its last, so a date as an end bound takes in the whole day.
    """
    text = text.strip()
    try:
        if _DATE.fullmatch(text):
            t = datetime.combine(date.fromisoformat(text), datetime.min.time())
            if end:
                t += timedelta(days=1, microseconds=-1)
        elif _TIME.fullmatch(text):
            t = datetime.fromisoformat(text)
        else:
            raise ValueError
    except ValueError:
        raise ValueError(f"{text!r} isn't a date (YYYY-MM-DD) or a time (YYYY-MM-DD HH:MM)") from None
    return t.replace(tzinfo=PARIS) if t.tzinfo is None else t


def published_between(docs: list[Document], start: datetime | None = None, end: datetime | None = None) -> list[Document]:
    """The documents published from `start` to `end`, both included; None for no bound. Order kept."""
    # By instant: datetimes in one zone compare by wall clock, which misplaces the repeated October hour.
    lo = start.timestamp() if start is not None else float("-inf")
    hi = end.timestamp() if end is not None else float("inf")
    if lo > hi:
        raise ValueError(f"start {start.isoformat()} is after end {end.isoformat()}")
    return [d for d in docs if lo <= d.published.timestamp() <= hi]


def parse_page(page: str, url: str = SEASON_URL) -> DocumentsPage:
    """Parse a season or event page fetched from `url`. ValueError if anything looks like the layout changed."""
    season, own_event = page_of(url)

    parser = _SeasonParser()
    parser.feed(page)
    parser.close()

    events: dict[str, Event] = {}
    for value, name in parser.options:
        if name == own_event:
            # Its own option links back to the season page, to clear the filter.
            events.setdefault(name, Event(name, url))
            continue
        link = urljoin(url, value)
        m = _EVENT_LINK.fullmatch(urlsplit(link).path)
        if not m:
            # Only an event page's other dropdowns hold /event/ links of another shape.
            if own_event is None and "/event/" in link:
                raise ValueError(f"event {name!r} links to {link}, not an event page of this season; has the page changed?")
            continue
        if int(m.group(1)) != season:
            raise ValueError(f"event {name!r} links to season {m.group(1)}, not {season}: {link}")
        events.setdefault(name, Event(name, link))
    if not events:
        raise ValueError(f"no events in the dropdown on {url}; has the page changed?")
    if own_event is not None and own_event not in events:
        raise ValueError(f"the event dropdown on {url} doesn't list {own_event!r}; is the name spelled as listed?")

    found: dict[str, Document] = {}
    for event, href, title, published in parser.items:
        doc_url = urljoin(url, href)
        if not is_fia_pdf(doc_url):
            log.warning("skipped %r (%s): not a PDF on %s", title, doc_url, HOST)
            continue
        if event is None:
            raise ValueError(f"{title!r} ({doc_url}) is not under an event; has the page changed?")
        if event not in events:
            raise ValueError(f"{title!r} is under {event!r}, which the event dropdown doesn't list")
        if own_event is not None and event != own_event:
            raise ValueError(f"{title!r} is under {event!r} on the page of {own_event!r}; has the page changed?")
        doc = Document(season, event, _parse_published(published, title), title, doc_url)
        first = found.setdefault(doc_url, doc)
        if first != doc:
            log.warning("%s listed twice: %s/%s kept, %s/%s ignored",
                        doc_url, first.event, first.published, doc.event, doc.published)
    # An event's page may have nothing yet; the season page always shows its latest event's.
    if not found and own_event is None:
        raise ValueError(f"no document PDFs found on {url}; has the page changed?")
    # Two URLs with one file_name would share a lake object, and the second would never be fetched.
    by_name: dict[str, list[str]] = {}
    for doc in found.values():
        by_name.setdefault(doc.file_name, []).append(doc.url)
    clashes = {name: urls for name, urls in by_name.items() if len(urls) > 1}
    if clashes:
        raise ValueError(f"documents that would share a lake name: {clashes}; file_name needs to tell them apart")
    # By instant: datetimes in one zone compare by wall clock, which misorders the repeated October hour.
    docs = sorted(found.values(), key=lambda d: (d.published.timestamp(), d.url), reverse=True)
    return DocumentsPage(season, own_event, list(events.values()), docs)


def download(doc: Document, path: Path | str) -> Path:
    """Save the PDF at `path`. FiaRefusedError if fia.com answers with anything but the PDF (see f1data.fia.client)."""
    return download_pdf(doc.url, path)


def _parse_published(text: str, title: str) -> datetime:
    m = _PUBLISHED.fullmatch(text)
    if not m or m.group(2) not in LABEL_OFFSET:
        raise ValueError(f"{title!r}: publish date {text!r} isn't 'Published on dd.mm.yy HH:MM CET'")
    wall = datetime.strptime(m.group(1), "%d.%m.%y %H:%M")
    first, second = wall.replace(tzinfo=PARIS), wall.replace(tzinfo=PARIS, fold=1)
    if first.utcoffset() == second.utcoffset():
        return first
    # Repeated or skipped in Paris: the label's offset decides. Through UTC, so the wall time kept
    # is one that exists and survives to_dict/from_dict unchanged.
    return wall.replace(tzinfo=timezone(LABEL_OFFSET[m.group(2)])).astimezone(UTC).astimezone(PARIS)


class _SeasonParser(HTMLParser):
    """Collects every dropdown <option> as (value, text), and (event, href, title, published) for each <a download>.

    A document belongs to the latest event heading (<div|a class="event-title">) before it. Only links
    in a <li class="document-row"> are documents; any other <a download> (a calendar, a press kit) is
    skipped with a warning. </option> and </li> may be left out, as HTML allows: an option also ends at
    the next <option> or </select>, a row at the next row or at the end of its list. A document link
    still open when its row ends is closed there: kept if it has a title and date, else skipped with a warning.
    """

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.options: list[tuple[str, str]] = []
        self.items: list[tuple[str | None, str, str, str]] = []
        self._event: str | None = None
        self._option: str | None = None
        self._link: dict[str, str] | None = None
        self._in_row = False
        self._row_lists = 0  # <ul>/<ol> opened inside the current row and not closed yet
        self._field: str | None = None
        self._field_tag: str | None = None
        self._depth = 0
        self._text: list[str] = []

    def handle_starttag(self, tag, attrs):
        if self._field == "option" and tag == "option":
            self._end_field()
        if self._field:
            # Inside a field: only track nesting, so a <div> in a title doesn't end it.
            if tag == self._field_tag:
                self._depth += 1
            return
        attrs = dict(attrs)
        classes = (attrs.get("class") or "").split()
        if tag == "li" and "document-row" in classes:
            if self._in_row:
                self._end_row()
            self._in_row, self._row_lists = True, 0
        elif self._in_row and tag in ("ul", "ol"):
            self._row_lists += 1
        elif tag == "option":
            self._option = attrs.get("value") or ""
            self._start("option", tag)
        elif "event-title" in classes:
            self._start("event", tag)
        elif tag == "a" and "download" in attrs and attrs.get("href"):
            if self._in_row:
                self._link = {"href": attrs["href"]}
            else:
                log.warning("skipped %s: a download link outside the document list", attrs["href"])
        elif self._link is not None and tag == "div" and "title" in classes:
            self._start("title", tag)
        elif self._link is not None and tag == "div" and "published" in classes:
            self._start("published", tag)

    def handle_data(self, data):
        if self._field:
            self._text.append(data)

    def handle_endtag(self, tag):
        if self._field:
            # Inside a field only its own end tag counts, as only its own start tag does.
            if self._field == "option" and tag == "select":
                self._end_field()
            elif tag == self._field_tag:
                self._depth -= 1
                if not self._depth:
                    self._end_field()
            return
        if self._in_row and tag in ("ul", "ol"):
            if self._row_lists:
                self._row_lists -= 1
            else:
                # The rows' own list closed, so the row did too.
                self._end_row()
        elif self._in_row and tag == "li" and not self._row_lists:
            self._end_row()
        elif tag == "a" and self._link is not None:
            self._end_link(closed=True)

    def close(self):
        super().close()
        if self._in_row:
            self._end_row()

    def _end_row(self):
        self._in_row = False
        if self._link is not None:
            # A link left open must not run into the next row.
            self._end_link(closed=False)

    def _end_link(self, *, closed: bool):
        link, self._link = self._link, None
        if "title" in link and "published" in link:
            self.items.append((self._event, link["href"], link["title"], link["published"]))
        elif closed:
            raise ValueError(f"document {link['href']} has no title or publish date; has the page changed?")
        else:
            log.warning("skipped %s: left open at the end of its row, with no title or publish date", link["href"])

    def _start(self, field: str, tag: str):
        self._field = field
        self._field_tag = tag
        self._depth = 1
        self._text = []

    def _end_field(self):
        text = " ".join("".join(self._text).split())
        if self._field == "option":
            self.options.append((self._option, text))
        elif self._field == "event":
            self._event = text
        elif self._link is not None:
            self._link[self._field] = text
        self._field = None
