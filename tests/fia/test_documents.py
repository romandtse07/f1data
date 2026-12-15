from datetime import datetime
from pathlib import Path

import pytest

from f1data.fia.documents import (
    ZONES,
    Document,
    Event,
    event_slug,
    missing,
    parse_season_page,
    season_of,
)

FIXTURE = Path(__file__).parent / "fixtures" / "season-2026-2072.html"
URL = "https://www.fia.com/documents/championships/fia-formula-one-world-championship-14/season/season-2026-2072"
CET = ZONES["CET"]


@pytest.fixture(scope="module")
def season():
    return parse_season_page(FIXTURE.read_text(encoding="utf-8"), URL)


def test_events(season):
    assert season.season == 2026
    assert len(season.events) == 23
    assert season.events[0] == Event("Abu Dhabi Grand Prix", f"{URL}/event/Abu%20Dhabi%20Grand%20Prix")
    sao_paulo = next(e for e in season.events if e.name.startswith("S"))
    assert sao_paulo.name == "São Paulo Grand Prix"
    assert sao_paulo.slug == "sao_paulo_grand_prix"


def test_documents(season):
    docs = season.documents
    assert len(docs) == 66
    assert {d.event for d in docs} == {"Abu Dhabi Grand Prix"}
    assert docs == sorted(docs, key=lambda d: d.published, reverse=True)
    newest = docs[0]
    assert newest == Document(
        2026, "Abu Dhabi Grand Prix", datetime(2026, 12, 12, 9, 15, tzinfo=CET),
        "DOC 67 - Decision - McLaren Right of Review (Document 62)",
        "https://www.fia.com/system/files/documents/"
        "doc_67_-_2026_abu_dhai_grand_prix_-_decision_-_mclaren_right_of_review_document_62.pdf",
    )
    # The FIA's misspelling stays.
    assert newest.lake_name == (
        "fia/documents/year=2026/event=abu_dhabi_grand_prix/"
        "2026-12-12T0915_doc_67_-_2026_abu_dhai_grand_prix_-_decision_-_mclaren_right_of_review_document_62.pdf"
    )
    # The other row layout: title and date straight in the link, no node wrapper.
    oldest = docs[-1]
    assert (oldest.title, oldest.published) == ("Doc 1 - Competition Visa", datetime(2026, 12, 2, 11, 1, tzinfo=CET))
    assert Document.from_dict(newest.to_dict()) == newest
    assert Document.from_dict(newest.to_dict()).lake_name == newest.lake_name


def test_missing_looks_under_every_event(season):
    docs = season.documents[:2]
    lake = [f"fia/documents/year=2026/event=renamed/{docs[0].file_name}"]
    assert missing(docs, lake) == docs[1:]


def test_event_slug():
    assert event_slug("Barcelona-Catalunya Grand Prix") == "barcelona_catalunya_grand_prix"
    assert event_slug("  Mexico City Grand Prix ") == "mexico_city_grand_prix"


def _page(rows: str, events: str = '<option value="0">Event</option>'
          '<option value="/documents/x/season/season-2026-2072/event/Qatar%20Grand%20Prix">Qatar Grand Prix</option>') -> str:
    return f"<select>{events}</select>{rows}"


def _row(href="/system/files/decision-document/doc.pdf", title="Doc 1", published="Published on 01.12.26 10:00 CET"):
    return (f'<li class="document-row"><a href="{href}" download><div class="title">{title}</div>'
            f'<div class="published">{published}</div></a></li>')


QATAR = '<div class="event-title active">Qatar Grand Prix</div>'


def test_summer_time_and_skipped_links():
    page = parse_season_page(_page(QATAR + _row(published="Published on 01.07.26 10:00 CEST")
                                   + _row(href="https://example.com/doc.pdf")
                                   + _row(href="/system/files/notes.docx")), URL)
    assert [d.published for d in page.documents] == [datetime(2026, 7, 1, 10, 0, tzinfo=ZONES["CEST"])]


@pytest.mark.parametrize("page, match", [
    (_page(QATAR + _row(published="Published on 01.12.26")), "isn't 'Published on"),
    (_page(QATAR + _row(published="Published on 01.12.26 10:00 GMT")), "isn't 'Published on"),
    (_page(_row()), "not under an event"),
    (_page('<div class="event-title">Monaco Grand Prix</div>' + _row()), "doesn't list"),
    (_page(QATAR, events=""), "no events"),
    (_page(QATAR), "no document PDFs"),
    (_page(QATAR + '<li class="document-row"><a href="/system/files/doc.pdf" download>'
                   '<div class="title">Doc 1</div></a></li>'), "no title or publish date"),
    (_page(QATAR + _row() + _row(href="/system/files/other/doc.pdf")), "share a lake name"),
    (_page(QATAR + _row(), events='<option value="/documents/x/season/season-2025-2071/event/Qatar">Qatar Grand Prix</option>'),
     "season 2025"),
])
def test_changed_layout_raises(page, match):
    with pytest.raises(ValueError, match=match):
        parse_season_page(page, URL)


def test_download_links_outside_the_document_list_are_skipped():
    page = parse_season_page(_page(
        '<a href="/system/files/calendar.pdf" download>Calendar</a>'
        + QATAR + _row()
        + '<a href="/system/files/press_kit.pdf" download><div class="title">Press kit</div></a>'), URL)
    assert [d.url for d in page.documents] == ["https://www.fia.com/system/files/decision-document/doc.pdf"]


def test_season_of():
    assert season_of(URL) == 2026
    assert season_of(URL.replace("season-2026-2072", "season-2024-2043") + "/") == 2024


@pytest.mark.parametrize("url", [
    "https://www.fia.com/documents",
    "http://www.fia.com/documents/championships/fia-formula-one-world-championship-14/season/season-2026-2072",
    "https://fia.com/documents/championships/fia-formula-one-world-championship-14/season/season-2026-2072",
    "https://www.fia.com/documents/championships/formula-2-championship-44/season/season-2026-2072",
    f"{URL}/event/Qatar%20Grand%20Prix",
    f"{URL}?page=2",
])
def test_not_a_season_page_raises(url):
    with pytest.raises(ValueError, match="not an F1 season documents page"):
        season_of(url)
    with pytest.raises(ValueError, match="not an F1 season documents page"):
        parse_season_page(_page(QATAR + _row()), url)
