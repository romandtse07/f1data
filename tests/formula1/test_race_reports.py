"""Pages cut down to the markup the parser reads (checked against the 2024 season's 2026-12-29); the wording is ours."""
from datetime import UTC, datetime

import pytest

from f1data.formula1.client import get_page
from f1data.formula1.race_reports import (
    list_races,
    read_article,
    report_name,
    report_url,
    split_report_name,
)


def _session(name: str, href: str | None) -> str:
    link = f'<a data-f1rd-a7s-click="race_session_report_click" href="{href}"><p>Report</p></a>' if href else ""
    return f"<li><span>21</span><span>{name}</span><span>07:00</span>{link}<a href='/en/x'>Results</a></li>"


ARTICLE = """<html><head><script type="application/ld+json">{"@type":"BreadcrumbList"}</script>
<script type="application/ld+json">{"@type":"NewsArticle","url":"https://www.formula1.com/en/latest/article/a.1Z",
"headline":"A wins","datePublished":"2024-04-21T08:59:42.705Z"}</script></head>
<body><h1>A wins</h1><p class="x">Driver <a href="/b">B</a> stopped &ndash; a suspected
 leak.</p><p></p><p>C won.</p><p>C won.</p></body></html>"""


def test_races_in_order_without_testing():
    html = ('<a href="/en/racing/2023/pre-season-testing">T</a><a href="/en/racing/2023/bahrain">B</a>'
            '<a href="/en/racing/2023/las-vegas">L</a><a href="/en/racing/2023/bahrain">B</a><a href="/en/racing/2024/china">C</a>')
    assert list_races(html, 2023) == ["bahrain", "las-vegas"]
    with pytest.raises(ValueError, match="no 2022 races"):
        list_races(html, 2022)


def test_the_races_own_report_not_another_sessions():
    page = _session("Sprint", "/en/latest/article/sprint.1A") + _session("Race", "/en/latest/article/race-day.2B")
    assert report_url(page) == "https://www.formula1.com/en/latest/article/race-day.2B"


def test_older_link_shape():
    page = _session("Race", "/en/latest/article.race-day.2B.html")
    assert report_url(page) == "https://www.formula1.com/en/latest/article/race-day.2B"


def test_no_race_report_yet_is_none_but_an_unknown_layout_fails():
    assert report_url(_session("Qualifying", "/en/latest/article/q.1A") + _session("Race", None)) is None
    with pytest.raises(ValueError, match="no sessions"):
        report_url("<p>new design</p>")
    with pytest.raises(ValueError, match="not an article link"):
        report_url(_session("Race", "https://example.com/a.1A"))


def test_a_cancelled_race_has_no_report():
    page = '<script type="application/ld+json">{"eventStatus":"https://schema.org/EventCancelled"}</script><h1>CALLED OFF</h1>'
    assert report_url(page) is None


def test_article_text_title_and_time():
    a = read_article(ARTICLE)
    assert a.paragraphs == ("Driver B stopped – a suspected leak.", "C won.")
    assert (a.title, a.url) == ("A wins", "https://www.formula1.com/en/latest/article/a.1Z")
    assert a.published == datetime(2024, 4, 21, 8, 59, 42, 705000, tzinfo=UTC)


def test_a_page_that_is_not_an_article():
    with pytest.raises(ValueError, match="no NewsArticle"):
        read_article("<p>hello</p>")


def test_lake_names():
    name = report_name(2024, "united-arab-emirates")
    assert name == "formula1/race_reports/year=2024/united-arab-emirates.html"
    assert split_report_name(name) == (2024, "united-arab-emirates")
    with pytest.raises(ValueError):
        report_name(2024, "../x")


@pytest.mark.parametrize("url", ["http://www.formula1.com/en", "https://example.com/", "https://www.formula1.com.evil.net/"])
def test_client_fetches_only_formula1(url):
    with pytest.raises(ValueError, match="not a formula1.com URL"):
        get_page(url)
