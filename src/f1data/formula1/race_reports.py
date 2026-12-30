"""Formula1.com race reports: find each race's, and read the text out of a saved one.

Checked 2026-12-29 on the 2024 season:
- a season page (/en/racing/2024) links a page per race, /en/racing/2024/china;
- a race page lists the weekend's sessions, each with its name and a "Report" link once there is
  one; the race's own is the one under "Race" (the others are practice, qualifying and sprints);
- some of those links have an older shape, article.<slug>.<id>.html, for the same article;
- an article carries its title and publish time as JSON-LD, and its text in <p> elements.

A race with no report yet, or a cancelled one, has no link. The page is saved as sent and never
fetched again, so a later edit on the site doesn't change what was read:

    formula1/race_reports/year=2024/china.html

    for race in list_races(get_page(season_url(2024)), 2024):
        url = report_url(get_page(race_url(2024, race)))
    article = read_article(get_page(url))
"""
import json
import re
from dataclasses import dataclass
from datetime import datetime
from html.parser import HTMLParser

from f1data.formula1 import REPORTS_FOLDER, SOURCE
from f1data.formula1.client import HOST

BASE_URL = f"https://{HOST}"
RACE_SESSION = "Race"
SESSIONS = {"Practice 1", "Practice 2", "Practice 3", "Sprint Shootout", "Sprint Qualifying", "Sprint", "Qualifying",
            RACE_SESSION}
# What the site calls a click on a session's "Report" link; the rest of its markup is generated class names.
_REPORT_CLICK = "race_session_report_click"
# In a race page's JSON-LD when the whole weekend was called off (Emilia Romagna 2023); it then lists no sessions.
_CANCELLED = "https://schema.org/EventCancelled"
_TESTING = re.compile(r"testing")
_ARTICLE = re.compile(r"^(?:https://www\.formula1\.com)?/en/latest/article[./]([a-z0-9-]+\.[A-Za-z0-9]+)(?:\.html)?$")
_LAKE_REPORT = re.compile(rf"^{SOURCE}/{REPORTS_FOLDER}/year=(\d{{4}})/([a-z0-9-]+)\.html$")


@dataclass(frozen=True)
class Article:
    url: str
    title: str
    published: datetime
    paragraphs: tuple[str, ...]

    @property
    def text(self) -> str:
        return "\n".join(self.paragraphs)


def season_url(year: int) -> str:
    return f"{BASE_URL}/en/racing/{year}"


def race_url(year: int, race: str) -> str:
    return f"{season_url(year)}/{race}"


def list_races(html: str, year: int) -> list[str]:
    """The season page's races in calendar order, as named in their URLs; ValueError if it links none."""
    races = dict.fromkeys(re.findall(rf'href="/en/racing/{year}/([a-z0-9-]+)"', html))
    found = [r for r in races if not _TESTING.search(r)]
    if not found:
        raise ValueError(f"no {year} races linked on the season page")
    return found


def report_url(html: str) -> str | None:
    """The race's own report from a race page; None if there is none (not run yet, or cancelled).

    ValueError if the page names no session at all: its layout changed, which mustn't pass for "no report".
    """
    page = _RacePage()
    page.feed(html)
    if not page.sessions_seen:
        if _CANCELLED in html:
            return None
        raise ValueError("no sessions on the race page")
    href = page.reports.get(RACE_SESSION)
    if href is None:
        return None
    m = _ARTICLE.match(href)
    if not m:
        raise ValueError(f"not an article link: {href!r}")
    return f"{BASE_URL}/en/latest/article/{m.group(1)}"


def read_article(html: str) -> Article:
    """The article on a report page; ValueError if the page isn't one."""
    page = _ArticlePage()
    page.feed(html)
    for block in page.json_ld:
        found = json.loads(block)
        if isinstance(found, dict) and found.get("@type") == "NewsArticle":
            break
    else:
        raise ValueError("no NewsArticle on the page")
    paragraphs = tuple(dict.fromkeys(p for p in page.paragraphs if p))
    if not paragraphs:
        raise ValueError(f"no text in {found['url']}")
    return Article(url=found["url"], title=found["headline"], published=datetime.fromisoformat(found["datePublished"]),
                   paragraphs=paragraphs)


def reports_prefix() -> str:
    """The lake folder every saved report is under."""
    return f"{SOURCE}/{REPORTS_FOLDER}/"


def report_name(year: int, race: str) -> str:
    """formula1/race_reports/year=<season>/<race>.html"""
    name = f"{reports_prefix()}year={year}/{race}.html"
    split_report_name(name)
    return name


def split_report_name(name: str) -> tuple[int, str]:
    """(2024, "china") from a report_name."""
    m = _LAKE_REPORT.match(name)
    if not m:
        raise ValueError(f"not a race report in the lake: {name!r}")
    return int(m.group(1)), m.group(2)


class _RacePage(HTMLParser):
    """Each session's report link: the first one after the session's name."""

    def __init__(self):
        super().__init__()
        self.reports: dict[str, str] = {}
        self.sessions_seen: set[str] = set()
        self._session: str | None = None

    def handle_data(self, data):
        if data.strip() in SESSIONS:
            self._session = data.strip()
            self.sessions_seen.add(self._session)

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "a" and a.get("data-f1rd-a7s-click") == _REPORT_CLICK and self._session and a.get("href"):
            self.reports.setdefault(self._session, a["href"])


class _ArticlePage(HTMLParser):
    def __init__(self):
        super().__init__()
        self.json_ld: list[str] = []
        self.paragraphs: list[str] = []
        self._into: str | None = None
        self._text: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag == "p":
            self._into, self._text = "p", []
        elif tag == "script" and dict(attrs).get("type") == "application/ld+json":
            self._into, self._text = "script", []

    def handle_data(self, data):
        if self._into:
            self._text.append(data)

    def handle_endtag(self, tag):
        if tag != self._into:
            return
        text = "".join(self._text)
        if tag == "script":
            self.json_ld.append(text)
        else:
            self.paragraphs.append(" ".join(text.split()))
        self._into = None
