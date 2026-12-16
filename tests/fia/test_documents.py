from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from f1data.fia.documents import (
    Document,
    Event,
    event_slug,
    find_event,
    missing,
    page_of,
    parse_page,
    paris_time,
    published_between,
    season_of,
)

FIXTURE = Path(__file__).parent / "fixtures" / "season-2026-2072.html"
EVENT_FIXTURE = Path(__file__).parent / "fixtures" / "event-2026-abu-dhabi-grand-prix.html"
URL = "https://www.fia.com/documents/championships/fia-formula-one-world-championship-14/season/season-2026-2072"
ABU_DHABI = f"{URL}/event/Abu%20Dhabi%20Grand%20Prix"
F1 = "/documents/championships/fia-formula-one-world-championship-14"
CET = timezone(timedelta(hours=1))
CEST = timezone(timedelta(hours=2))


@pytest.fixture(scope="module")
def season():
    return parse_page(FIXTURE.read_text(encoding="utf-8"), URL)


def test_events(season):
    assert (season.season, season.event) == (2026, None)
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
          f'<option value="{F1}/season/season-2026-2072/event/Qatar%20Grand%20Prix">Qatar Grand Prix</option>') -> str:
    return f"<select>{events}</select>{rows}"


def _row(href="/system/files/decision-document/doc.pdf", title="Doc 1", published="Published on 01.12.26 10:00 CET"):
    return (f'<li class="document-row"><a href="{href}" download><div class="title">{title}</div>'
            f'<div class="published">{published}</div></a></li>')


QATAR = '<div class="event-title active">Qatar Grand Prix</div>'


def test_skipped_links():
    page = parse_page(_page(QATAR + _row()
                                   + _row(href="https://example.com/doc.pdf")
                                   + _row(href="/system/files/notes.docx")), URL)
    assert [d.url for d in page.documents] == ["https://www.fia.com/system/files/decision-document/doc.pdf"]


@pytest.mark.parametrize("shown, offset", [
    ("01.07.26 10:00 CEST", CEST),
    # Paris time whatever the label: a summer time labelled CET is still +02:00.
    ("01.07.26 10:00 CET", CEST),
    ("01.12.26 10:00 CEST", CET),
    # 02:30 happens twice on 2026-10-25; the label says which.
    ("25.10.26 02:30 CEST", CEST),
    ("25.10.26 02:30 CET", CET),
])
def test_publish_times_are_paris_time(shown, offset):
    page = parse_page(_page(QATAR + _row(published=f"Published on {shown}")), URL)
    published = page.documents[0].published
    assert published.utcoffset() == offset.utcoffset(None)
    assert published.strftime("%H:%M") == shown[9:14]
    doc = page.documents[0]
    assert Document.from_dict(doc.to_dict()) == doc
    assert Document.from_dict(doc.to_dict()).lake_name == doc.lake_name


@pytest.mark.parametrize("shown, stored, offset", [
    # 02:00 to 03:00 doesn't exist in Paris on 2026-03-29: read with the label's offset, kept as a time that does.
    ("29.03.26 02:30 CET", "2026-03-29T0330", CEST),
    ("29.03.26 02:30 CEST", "2026-03-29T0130", CET),
])
def test_skipped_hour_is_stored_as_a_time_that_exists(shown, stored, offset):
    doc = parse_page(_page(QATAR + _row(published=f"Published on {shown}")), URL).documents[0]
    assert doc.file_name.startswith(stored + "_")
    assert doc.published.utcoffset() == offset.utcoffset(None)
    again = Document.from_dict(doc.to_dict())
    assert again == doc
    assert again.file_name == doc.file_name


def test_repeated_hour_sorts_by_instant():
    # On 2026-10-25, 02:10 CET comes an hour after 02:50 CEST though its wall clock is earlier.
    page = parse_page(_page(QATAR + _row(href="/system/files/first.pdf", published="Published on 25.10.26 02:50 CEST")
                                   + _row(href="/system/files/second.pdf", published="Published on 25.10.26 02:10 CET")), URL)
    assert [d.url.rsplit("/", 1)[-1] for d in page.documents] == ["second.pdf", "first.pdf"]


def test_unclosed_options_and_rows():
    page = _page(
        QATAR
        + '<ul><li class="document-row"><a href="/system/files/a.pdf" download><div class="title">A</div>'
          '<div class="published">Published on 01.12.26 10:00 CET</div></a>'
        + '<li class="document-row"><a href="/system/files/b.pdf" download><div class="title">B</div>'
          '<div class="published">Published on 01.12.26 11:00 CET</div></a></ul>'
        + '<a href="/system/files/calendar.pdf" download>Calendar</a>',
        events='<option value="0">Event'
               f'<option value="{F1}/season/season-2026-2072/event/Qatar%20Grand%20Prix">Qatar Grand Prix'
               f'<option value="{F1}/season/season-2026-2072/event/Monaco%20Grand%20Prix">Monaco Grand Prix',
    )
    season = parse_page(page, URL)
    assert [e.name for e in season.events] == ["Qatar Grand Prix", "Monaco Grand Prix"]
    # The calendar link after the list isn't taken for a third row.
    assert [d.title for d in season.documents] == ["B", "A"]


def test_row_ends_at_its_list_with_a_nested_list_inside():
    page = _page(QATAR + '<ul><li class="document-row"><ul><li>note</li></ul>'
                         '<a href="/system/files/a.pdf" download><div class="title">A</div>'
                         '<div class="published">Published on 01.12.26 10:00 CET</div></a></ul>'
                 + '<a href="/system/files/calendar.pdf" download>Calendar</a>')
    assert [d.title for d in parse_page(page, URL).documents] == ["A"]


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
    (_page(QATAR + _row(), events=f'<option value="{F1}/season/season-2025-2071/event/Qatar">Qatar Grand Prix</option>'),
     "season 2025"),
])
def test_changed_layout_raises(page, match):
    with pytest.raises(ValueError, match=match):
        parse_page(page, URL)


def test_download_links_outside_the_document_list_are_skipped():
    page = parse_page(_page(
        '<a href="/system/files/calendar.pdf" download>Calendar</a>'
        + QATAR + _row()
        + '<a href="/system/files/press_kit.pdf" download><div class="title">Press kit</div></a>'), URL)
    assert [d.url for d in page.documents] == ["https://www.fia.com/system/files/decision-document/doc.pdf"]


def test_season_of():
    assert season_of(URL) == 2026
    assert season_of(URL.replace("season-2026-2072", "season-2024-2043") + "/") == 2024
    assert page_of(URL) == (2026, None)
    assert page_of(f"{URL}/event/S%C3%A3o%20Paulo%20Grand%20Prix") == (2026, "São Paulo Grand Prix")


@pytest.mark.parametrize("url", [
    "https://www.fia.com/documents",
    "http://www.fia.com/documents/championships/fia-formula-one-world-championship-14/season/season-2026-2072",
    "https://fia.com/documents/championships/fia-formula-one-world-championship-14/season/season-2026-2072",
    "https://www.fia.com/documents/championships/formula-2-championship-44/season/season-2026-2072",
    f"{URL}/event/Qatar%20Grand%20Prix/season/season-2025-2071",
    f"{URL}/event/",
    f"{URL}?page=2",
])
def test_not_a_season_page_raises(url):
    with pytest.raises(ValueError, match="not an F1 season or event documents page"):
        season_of(url)
    with pytest.raises(ValueError, match="not an F1 season or event documents page"):
        parse_page(_page(QATAR + _row()), url)


ROW_A = ('<li class="document-row"><a href="/system/files/a.pdf" download><div class="title">A</div>'
         '<div class="published">Published on 01.12.26 10:00 CET</div>')
ROW_B = _row(href="/system/files/b.pdf", title="B", published="Published on 01.12.26 11:00 CET")


def test_end_tags_inside_a_field_are_ignored():
    page = _page(QATAR + '<ul><li class="document-row"><a href="/system/files/a.pdf" download>'
                         '<div class="title">A </a></li></ul> B</div>'
                         '<div class="published">Published on 01.12.26 10:00 CET</div></a></li></ul>')
    assert [d.title for d in parse_page(page, URL).documents] == ["A B"]


@pytest.mark.parametrize("ending", ["</li>" + ROW_B + "</ul>", ROW_B + "</ul>", "</ul>" + ROW_B, ""])
def test_complete_link_left_open_is_kept_when_its_row_ends(ending):
    # A's link has no </a>: it ends with its row (its </li>, the next row, its list's end or the page's
    # end) instead of running into the next row.
    page = _page(QATAR + "<ul>" + ROW_A + ending)
    titles = [d.title for d in parse_page(page, URL).documents]
    assert titles == (["B", "A"] if ending else ["A"])


def test_incomplete_link_left_open_is_skipped_with_a_warning(caplog):
    page = _page(QATAR + '<ul><li class="document-row"><a href="/system/files/a.pdf" download>'
                         '<div class="title">A</div></li>' + ROW_B + "</ul>")
    assert [d.title for d in parse_page(page, URL).documents] == ["B"]
    assert "left open at the end of its row" in caplog.text


@pytest.fixture(scope="module")
def abu_dhabi():
    return parse_page(EVENT_FIXTURE.read_text(encoding="utf-8"), ABU_DHABI)


def test_event_page(abu_dhabi, season):
    assert (abu_dhabi.season, abu_dhabi.event) == (2026, "Abu Dhabi Grand Prix")
    # Not the other dropdowns' links: seasons (.../event/<name>/season/...) and the championship.
    assert [e.name for e in abu_dhabi.events] == [e.name for e in season.events]
    assert abu_dhabi.events[0] == Event("Abu Dhabi Grand Prix", ABU_DHABI)
    assert abu_dhabi.events[1] == season.events[1]
    assert abu_dhabi.documents == season.documents


def test_find_event(season):
    assert find_event(season, " Abu Dhabi Grand Prix ").url == ABU_DHABI
    assert find_event(season, "São Paulo Grand Prix").url == f"{URL}/event/S%C3%A3o%20Paulo%20Grand%20Prix"
    with pytest.raises(ValueError, match="no event 'Abu Dhabi GP' in season 2026; the events are: Abu Dhabi Grand Prix, "):
        find_event(season, "Abu Dhabi GP")


def test_event_page_with_no_documents_yet():
    events = f'<option value="{F1}/season/season-2026-2072">Qatar Grand Prix</option>'
    page = parse_page(_page(QATAR, events=events), f"{URL}/event/Qatar%20Grand%20Prix")
    assert (page.event, page.documents) == ("Qatar Grand Prix", [])


def test_season_page_event_link_of_another_shape_raises():
    events = f'<option value="/documents/season/season-2025-2071/event/Qatar%20Grand%20Prix">Qatar Grand Prix</option>'
    with pytest.raises(ValueError, match="not an event page of this season"):
        parse_page(_page(QATAR + _row(), events=events), URL)


def test_event_page_must_list_its_event():
    with pytest.raises(ValueError, match="doesn't list 'Monaco Grand Prix'"):
        parse_page(_page(QATAR + _row()), f"{URL}/event/Monaco%20Grand%20Prix")


def test_event_page_documents_must_be_under_its_event():
    events = (f'<option value="{F1}/season/season-2026-2072">Qatar Grand Prix</option>'
              f'<option value="{F1}/season/season-2026-2072/event/Monaco%20Grand%20Prix">Monaco Grand Prix</option>')
    page = parse_page(_page(QATAR + _row(), events=events), f"{URL}/event/Qatar%20Grand%20Prix")
    assert [d.event for d in page.documents] == ["Qatar Grand Prix"]
    with pytest.raises(ValueError, match="on the page of 'Qatar Grand Prix'"):
        parse_page(_page('<div class="event-title">Monaco Grand Prix</div>' + _row(), events=events),
                   f"{URL}/event/Qatar%20Grand%20Prix")


def test_paris_time():
    assert paris_time("2026-12-05") == datetime(2026, 12, 5, tzinfo=CET)
    assert paris_time(" 2026-12-05 ", end=True) == datetime(2026, 12, 5, 23, 59, 59, 999999, tzinfo=CET)
    assert paris_time("2026-07-05 14:30") == datetime(2026, 7, 5, 14, 30, tzinfo=CEST)
    assert paris_time("2026-12-05T14:30", end=True) == datetime(2026, 12, 5, 14, 30, tzinfo=CET)
    assert paris_time("2026-12-05T13:30Z") == datetime(2026, 12, 5, 14, 30, tzinfo=CET)
    assert paris_time("2026-12-05 14:30:15+01:00") == datetime(2026, 12, 5, 14, 30, 15, tzinfo=CET)
    for text in ["05.12.26", "20261205", "2026-12-05T14", "2026-W49", ""]:
        with pytest.raises(ValueError, match="isn't a date"):
            paris_time(text)


def test_published_between(season):
    docs = season.documents
    friday = published_between(docs, paris_time("2026-12-04"), paris_time("2026-12-04", end=True))
    assert friday and all(d.published.date().isoformat() == "2026-12-04" for d in friday)
    assert friday == [d for d in docs if d in friday]  # newest first still
    newest = docs[0].published
    assert published_between(docs, newest) == [d for d in docs if d.published == newest]
    assert published_between(docs, end=docs[-1].published) == [docs[-1]]
    assert published_between(docs) == docs
    with pytest.raises(ValueError, match="is after end"):
        published_between(docs, paris_time("2026-12-05"), paris_time("2026-12-04"))


def test_published_between_the_repeated_october_hour():
    # 02:10 CET is 01:10 UTC, forty minutes after 02:30 CEST (00:30 UTC), though its wall clock is earlier.
    page = parse_page(_page(QATAR + _row(published="Published on 25.10.26 02:10 CET")), URL)
    bound = paris_time("2026-10-25 02:30")
    assert bound.utcoffset() == timedelta(hours=2)
    assert published_between(page.documents, end=bound) == []
    assert published_between(page.documents, start=bound) == page.documents
    with pytest.raises(ValueError, match="is after end"):
        published_between([], page.documents[0].published, bound)
