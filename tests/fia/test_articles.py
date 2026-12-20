from datetime import date
from pathlib import Path

import pyarrow.parquet as pq
import pytest

from f1data.fia.articles import (
    SCHEMA,
    UnknownLayout,
    classic,
    empty_table,
    financial,
    lake_name_of,
    layout_of,
    numbered,
    parse,
    sectioned,
    to_table,
)
from f1data.lake import lake_table_of, partition_values, write_parquet

FIXTURES = Path(__file__).parent / "fixtures"
# Excerpts of the regulations as published: a few pages each, page numbers are the excerpt's.
CLASSIC = FIXTURES / "regulations-2025-sporting-iss05-excerpt.pdf"
SECTIONED = FIXTURES / "regulations-2026-section-b-iss09-excerpt.pdf"
NUMBERED = FIXTURES / "regulations-2023-technical-iss06-excerpt.pdf"
FINANCIAL = FIXTURES / "regulations-2024-financial-iss20-excerpt.pdf"


@pytest.fixture(scope="module")
def classic_rows():
    return parse(CLASSIC, document="fia/regulations/year=2025/2025-04-30_fia_2025_sporting_-_issue_5.pdf")


@pytest.fixture(scope="module")
def sectioned_rows():
    return parse(SECTIONED, document="fia/regulations/year=2026/2026-10-19_fia_2026_section_b_-_iss_09.pdf")


@pytest.fixture(scope="module")
def numbered_rows():
    return parse(NUMBERED, document="fia/regulations/year=2023/2023-04-25_fia_2023_technical_-_issue_6.pdf")


@pytest.fixture(scope="module")
def financial_rows():
    return parse(FINANCIAL, document="fia/regulations/year=2024/2024-04-30_fia_financial_-_issue_20.pdf")


def by_id(rows, provision, occurrence=1):
    return next(r for r in rows if r["provision"] == provision and r["occurrence"] == occurrence)


def test_layout_is_told_from_page_one():
    assert layout_of("2025 FORMULA ONE SPORTING REGULATIONS\nPUBLISHED ON 30 APRIL 2025\nIssue 5") is classic
    assert layout_of("SECTION B: SPORTING REGULATIONS\nVersion: Issue 09\nDate: 01/10/2026") is sectioned
    with pytest.raises(UnknownLayout):
        layout_of("2026 FORMULA 1 TECHNICAL REGULATIONS\nPublished on 1 May 2026")


def test_document_name_must_carry_the_listing_date():
    with pytest.raises(ValueError, match="listing's date"):
        parse(CLASSIC, document="fia/regulations/year=2025/no_date.pdf")


def test_classic_cover(classic_rows):
    r = classic_rows[0]
    assert (r["layout"], r["title"], r["section"], r["issue"]) == ("classic", "2025 FORMULA ONE SPORTING REGULATIONS", None, 5)
    assert (r["issue_date"], r["wmsc_approved"], r["published"]) == (date(2025, 4, 30), None, date(2025, 4, 30))
    assert r["convention"].startswith("Black text:") and "Pink Text" in r["convention"]


def test_classic_articles_and_sub_articles(classic_rows):
    first = [(r["provision"], r["level"], r["parent"], r["heading"]) for r in classic_rows[:3]]
    assert first == [("1", 1, None, "REGULATIONS"), ("1.1", 2, "1", None), ("1.2", 2, "1", None)]
    assert by_id(classic_rows, "48")["heading"] == "FALSE START"
    assert by_id(classic_rows, "1.1")["text"].startswith("The FIA will organise the FIA Formula One World Championship")
    assert [r["ordinal"] for r in classic_rows] == list(range(1, len(classic_rows) + 1))


def test_classic_keeps_a_number_the_fia_repeats(classic_rows):
    first, second = by_id(classic_rows, "23.6"), by_id(classic_rows, "23.6", 2)
    assert first["text"].startswith("Each Competitor will be permitted") and not first["changed"]
    assert second["text"].startswith("No later than 12 hours") and second["changed"]


def test_classic_citations(classic_rows):
    assert by_id(classic_rows, "48.1")["cites"] == ["54.3a", "54.3b", "54.3c", "44.10b"]
    assert classic.cites("in accordance with Article 12.1 of the Code and Article 3.2") == ["3.2"]


def test_classic_appendix_takes_its_title_from_the_next_line(classic_rows):
    a = by_id(classic_rows, "Appendix 1")
    assert (a["part"], a["level"], a["heading"]) == ("appendix", 1, "INFORMATION REQUIRED BY THE FIA 90 DAYS BEFORE A COMPETITION")
    assert a["text"].startswith("PART A.")


def test_running_headers_and_footers_are_left_out(classic_rows, sectioned_rows):
    text = "\n".join(r["text"] or "" for r in classic_rows + sectioned_rows)
    assert "Sporting Regulations 2/119" not in text
    assert "Internationale de l" not in text
    assert "SECTION B: SPORTING REGULATIONS" not in text


def test_sectioned_cover(sectioned_rows):
    r = sectioned_rows[0]
    assert (r["layout"], r["title"], r["section"], r["issue"]) == ("sectioned", "SECTION B: SPORTING REGULATIONS", "B", 9)
    assert (r["issue_date"], r["wmsc_approved"]) == (date(2026, 10, 1), date(2026, 9, 30))
    assert "[Green Text]" in r["convention"]


def test_sectioned_levels_and_governance(sectioned_rows):
    b1 = by_id(sectioned_rows, "B1")
    assert (b1["level"], b1["heading"], b1["text"]) == (1, "ORGANISATION OF A COMPETITION", None)
    assert b1["governance"] == "Advisory Committee: SAC\nGovernance: F1 Commission / WMSC"
    assert (by_id(sectioned_rows, "B1.1")["heading"], by_id(sectioned_rows, "B1.1")["parent"]) == ("General Principles & Provisions", "B1")
    sub = by_id(sectioned_rows, "B1.1.1")
    assert (sub["level"], sub["parent"]) == (3, "B1.1")
    assert sub["text"].startswith("A Competition commences four (4) hours before FP1")


def test_sectioned_provision_replaced_whole(sectioned_rows):
    old, new = by_id(sectioned_rows, "B1.5.11"), by_id(sectioned_rows, "B1.5.11", 2)
    assert old["deleted"] and old["text"] is None and old["deleted_text"].startswith("Rain Hazard")
    assert not new["deleted"] and new["text"].startswith("Normal & Low Grip Condition(s)")


def test_sectioned_words_struck_inside_a_provision(sectioned_rows):
    r = by_id(sectioned_rows, "B1.6.2")
    assert r["changed"] and not r["deleted"]
    assert "in any way that could endanger" in r["deleted_text"]
    assert "in any way that could endanger" not in r["text"]
    assert "creates an unsafe situation for" in r["text"]
    struck = [s for s in r["spans"] if s["struck"]]
    assert struck and all(s["colour"] == "#ff00ff" and s["role"] == "changed" for s in struck)


def test_sectioned_references_stay_in_the_text(sectioned_rows):
    r = by_id(sectioned_rows, "B1.6.1")
    assert r["reference_notes"] == "FIA-F1-DOC-079."
    assert "FIA-F1-DOC-079." in r["text"]
    assert r["cites"] == ["B5.3.3", "B5.14.4a", "B5.3", "B5.14"]


def test_sectioned_citations():
    assert sectioned.cites("as described in Article B5.15.2(f), and Articles C4.6b and B1.2") == ["B5.15.2f", "C4.6b", "B1.2"]


def test_ligatures_are_read_once(sectioned_rows):
    assert "Chief Medical Officer (CMO)" in by_id(sectioned_rows, "B1.1.5")["text"]


def test_table_round_trips_through_parquet(classic_rows, sectioned_rows, tmp_path):
    path = write_parquet(to_table(classic_rows + sectioned_rows), tmp_path / "part-0.parquet")
    back = pq.read_table(path)
    assert back.schema.remove(back.schema.get_field_index("_extracted_at")).equals(SCHEMA)
    assert back.num_rows == len(classic_rows) + len(sectioned_rows)


def test_each_pdf_gets_its_own_lake_file():
    name = lake_name_of("fia/regulations/year=2026/2026-10-19_fia_2026_f1_regulations_-_section_b_sporting_-_iss_09.pdf")
    assert name == "fia/regulation_provisions/year=2026/2026-10-19_fia_2026_f1_regulations_-_section_b_sporting_-_iss_09.parquet"
    assert (lake_table_of(name), partition_values(name)) == ("fia/regulation_provisions", {"year": 2026})
    with pytest.raises(ValueError, match="not a regulation PDF"):
        lake_name_of("fia/documents/year=2026/event=x/doc.pdf")


def test_unknown_layout_gets_an_empty_table_of_the_same_schema():
    table = empty_table()
    assert table.num_rows == 0 and table.schema.equals(SCHEMA)


def _bold_line(text):
    from f1data.fia.articles.pdf import Line, Span
    return Line(1, 70.0, 42.6, [Span(text, 1, 70.0, 42.6, "Aptos,Bold", 11.0, True, "#002d5f", False)])


def test_sectioned_headings_may_space_the_colon():
    # Issue 01 of the 2026 Section B writes "ARTICLE B1 : ...", later issues "ARTICLE B1: ...".
    for text in ("ARTICLE B1 : ORGANISATION OF A COMPETITION", "ARTICLE B1: ORGANISATION OF A COMPETITION"):
        h = sectioned.heading(_bold_line(text), "B", in_appendix=False)
        assert (h.provision, h.title) == ("B1", "ORGANISATION OF A COMPETITION")
    h = sectioned.heading(_bold_line("APPENDIX B1 : DEFINITIONS"), "B", in_appendix=False)
    assert (h.provision, h.part) == ("Appendix B1", "appendix")
    cover = sectioned.cover("SECTION B : SPORTING\nSECTION B: SPORTING REGULATIONS\nVersion: Issue 1\nDate: 10/10/2024")
    assert (cover.section, cover.title, cover.issue) == ("B", "SECTION B: SPORTING REGULATIONS", 1)


def test_classic_cover_month_in_any_case():
    cover = classic.cover("2024 FORMULA ONE SPORTING REGULATIONS\nPUBLISHED ON 25 October 2023\nIssue 2\n")
    assert (cover.issue, cover.issue_date) == (2, date(2023, 10, 25))


def test_classic_body_starts_after_the_contents():
    # A contents line in bold at the margin ends with its page number; the article itself doesn't.
    assert not classic.starts_body(_bold_line("1) REGULATIONS 3"), None)
    assert classic.starts_body(_bold_line("1) REGULATIONS"), None)


def test_classic_citations_of_another_document_cover_the_whole_list():
    # "of the Code" belongs to every number before it; a second "Article" starts a new citation.
    assert classic.cites("Articles 3.2 and 12.1 of the Code") == []
    assert classic.cites("Article 3.2 and Article 12.1 of the Code") == ["3.2"]


def test_line_starts_at_its_first_visible_glyph():
    from f1data.fia.articles.pdf import _line

    def char(text, x0):
        return {"text": text, "x0": x0, "x1": x0 + 5, "top": 100.0, "bottom": 110.0, "size": 10.0,
                "fontname": "ABCDEF+Calibri-Bold", "non_stroking_color": (0,)}

    line = _line([char(" ", 40.0), char(" ", 45.0), char("4", 90.0), char("8", 95.0)], 1, [])
    assert (line.x0, line.text) == (90.0, "48")


def test_classic_cites_whole_articles():
    assert classic.cites("in accordance with Article 48 the stewards") == ["48"]
    assert classic.cites("see Article 48.") == ["48"]
    assert classic.cites("Articles 48, 49.1 and 50") == ["48", "49.1", "50"]
    assert classic.cites("Article 12 of the Code") == []
    # After a singular "Article" a bare number is a count, not another article.
    assert classic.cites("Article 48 and 3 grid places") == ["48"]
    assert classic.cites("Article 2025 season") == []


def test_sectioned_cites_whole_articles_only_after_the_word_article():
    assert sectioned.cites("see Article B1") == ["B1"]
    assert sectioned.cites("Articles B1, B2 and B3.1") == ["B1", "B2", "B3.1"]
    assert sectioned.cites("APPENDIX B1 applies") == []


def test_a_later_whole_number_that_counts_something_isnt_cited():
    assert classic.cites("Articles 3.2 and 100 laps") == ["3.2"]
    assert classic.cites("Articles 48 and 49 apply") == ["48", "49"]
    assert sectioned.cites("Article A1 and F1 teams") == ["A1"]
    assert sectioned.cites("Articles A1 and F1 teams") == ["A1"]


def test_an_unreadable_cover_is_a_parse_error():
    from f1data.fia.articles import ParseError
    with pytest.raises(ParseError):
        classic.cover("2024 FORMULA ONE SPORTING REGULATIONS\nIssue 2\n")
    with pytest.raises(ParseError):
        classic.cover("2024 FORMULA ONE SPORTING REGULATIONS\nPUBLISHED ON 31 Octember 2023\nIssue 2\n")
    with pytest.raises(ParseError):
        sectioned.cover("SECTION B: SPORTING REGULATIONS\nVersion: Issue 1\nDate: 31/02/2026")


def _styled(*runs, x0=42.6):
    """A bold line of (text, struck) runs."""
    from f1data.fia.articles.pdf import Line, Span
    return Line(1, 70.0, x0, [Span(t, 1, 70.0, x0, "Calibri-Bold", 11.0, True, "#ff00ff", struck) for t, struck in runs])


def _read(layout, section, line):
    """(provision, title, deleted, the rest of the line) of the heading `line` starts."""
    from f1data.fia.articles import _heading
    h, deleted = _heading(layout, line, section, False)
    return h.provision, h.title, deleted, line.text[h.consumed:]


def test_a_renumbered_heading_takes_the_number_in_force():
    # 2024 Sporting issue 3, 2026 Section C issue 14, 2027 Section A issue 1 and Section C issue 5.
    assert _read(classic, None, _styled(("5.", False), ("5", True), ("4 Text", False))) == ("5.4", None, False, " Text")
    assert _read(sectioned, "C", _styled(("C18.5.", False), ("7", True), ("6 Text", False)))[0] == "C18.5.6"
    assert _read(sectioned, "C", _styled(("C5.13.", False), ("8", True), (" 7 Text", False))) == ("C5.13.7", None, False, " Text")
    line = _styled(("APPENDIX A", False), ("7", True), ("6: SUPPLY", False))
    assert _read(sectioned, "A", line) == ("Appendix A6", "SUPPLY", False, "")


def test_struck_text_after_a_number_stays_out_of_it():
    # 2024 Sporting issue 3, 44.1: "50" struck, "40" in its place.
    line = _styled(("44.1", False), (" 50", True), ("40 minutes", False))
    assert _read(classic, None, line) == ("44.1", None, False, " 5040 minutes")
    line = _styled(("C5.4.12", False), (" All of this is struck", True))
    assert _read(sectioned, "C", line) == ("C5.4.12", None, False, " All of this is struck")


def test_a_title_leaves_out_its_struck_words():
    line = _styled(("B1.10", False), (" On-Track", True), (" Incidents & Penalties", False), (" Sanctions", True))
    assert _read(sectioned, "B", line) == ("B1.10", "Incidents & Penalties", False, "")


def test_a_heading_struck_whole_is_deleted():
    assert _read(sectioned, "B", _styled(("B1.4 Insurance", True))) == ("B1.4", "Insurance", True, "")


def test_sectioned_body_starts_at_an_article():
    # Section A's contents has a line that wraps before its page number.
    assert not sectioned.starts_body(_bold_line("APPENDIX A4: ENTRY FORM FOR THE CHAMPIONSHIP AND"), "A")
    assert sectioned.starts_body(_bold_line("ARTICLE A1: GENERAL PRINCIPLES"), "A")


def test_covers_write_the_issue_in_several_ways():
    title = "2022 FORMULA ONE SPORTING REGULATIONS\n"
    for first_page in (title + "PUBLISHED ON 15 MARCH 2022\nISSUE 5", title + "PUBLISHED ON 15 MARCH 2022 \u2013 ISSUE 5"):
        assert layout_of(first_page) is classic
        assert (classic.cover(first_page).issue, classic.cover(first_page).issue_date) == (5, date(2022, 3, 15))
    first_page = "SECTION F: OPERATIONAL REGULATIONS\nVersion: Version 1.0\nStatus: Released\nDate: 11/12/2024"
    assert layout_of(first_page) is sectioned
    assert sectioned.cover(first_page).issue == 1


def test_classic_footer_is_told_by_its_text():
    # 2023 Sporting issue 8: the body reaches 793 points down, and the footer is at 791 on some pages.
    for text in ("2023 Formula 1 Sporting Regulations 25/108 06 December 2023", "\u00a92023 F\u00e9d\u00e9ration Internationale de l\u2019Automobile Issue 8"):
        assert classic.FOOTER.search(text)
    assert not classic.FOOTER.search("26) GENERAL SAFETY")
    assert not classic.FOOTER.search("addition to or instead of any other penalties available to them under the Code.")


def test_sectioned_footer_is_told_by_its_text():
    for text in ("2026 Formula 1 Regulations : Operational Regulations 31 July 2025",
                 "2026 Formula 1 Regulations - Section F [Operational] 01 October 2026",
                 "2026 Formula 1: Operational Regulations 27 February 2026",
                 "2026 Form ula 1 Regulations: Financial Regulations"):
        assert sectioned.FOOTER.search(text)
    assert not sectioned.FOOTER.search("2026 Formula 1 Regulations shall apply")


def test_numbered_cover(numbered_rows):
    r = numbered_rows[0]
    assert (r["layout"], r["title"], r["section"], r["issue"]) == ("numbered", "2023 FORMULA 1 TECHNICAL REGULATIONS", None, 6)
    assert r["issue_date"] == date(2023, 4, 25)


def test_numbered_levels_and_titles(numbered_rows):
    first = [(r["provision"], r["level"], r["parent"], r["heading"]) for r in numbered_rows[:3]]
    assert first == [("1", 1, None, "GENERAL PRINCIPLES"), ("1.1", 2, "1", "Formula One World Championship"), ("1.1.1", 3, "1.1", None)]


def test_numbered_number_may_be_indented(numbered_rows):
    # 12.5.2 is printed well right of 12.5.1.
    assert [r["provision"] for r in numbered_rows if r["parent"] == "12.5"] == ["12.5.1", "12.5.2", "12.5.3", "12.5.4"]
    assert by_id(numbered_rows, "12.5.2")["text"].startswith("Helmet Position")


def test_numbered_appendix_title_goes_on_in_the_next_line(numbered_rows):
    a = by_id(numbered_rows, "Appendix 4")
    assert (a["part"], a["heading"]) == ("appendix", "2022-2025 POWER UNIT, FUEL AND ENGINE OIL HOMOLOGATION")


def _numbered_line(*runs, x0=70.9):
    """A line of (text, size, bold) runs."""
    from f1data.fia.articles.pdf import Line, Span
    return Line(1, 70.0, x0, [Span(t, 1, 70.0, x0, "Calibri", size, bold, "#000000", False) for t, size, bold in runs])


def test_numbered_number_with_a_space_in_it():
    # 2026 Power Unit Technical issue 1.
    line = _numbered_line(("15.1. 8", 9.0, False), (" Composite Materials", 11.0, False))
    assert _read(numbered, None, line) == ("15.1.8", None, False, " Composite Materials")


def test_numbered_title_in_two_sizes():
    # 2024 Technical issue 8.
    line = _numbered_line(("5.17 Materi", 11.0, True), ("als and construction", 12.0, True))
    assert _read(numbered, None, line) == ("5.17", "Materials and construction", False, "")


def test_numbered_reference_at_the_start_of_an_indented_line_is_text():
    line = _numbered_line(("12.5.2 must be met by the", 11.0, False), x0=104.9)
    assert numbered.heading(line, None, in_appendix=False) is None


def test_numbered_number_in_a_table_is_text():
    # 2026 Technical issue 8, the apertures of 3.16.
    for runs in ([("3.16.10", 9.0, False)], [("3.16.12", 9.0, False), (" i. Must lie inboard", 9.0, False)]):
        assert numbered.heading(_numbered_line(*runs, x0=128.0), None, in_appendix=False) is None


def test_financial_cover(financial_rows):
    r = financial_rows[0]
    assert (r["layout"], r["title"], r["section"], r["issue"]) == ("financial", "FORMULA 1 FINANCIAL REGULATIONS", None, 20)
    assert r["issue_date"] == date(2024, 4, 30)


def test_financial_caption_is_the_next_provisions_heading(financial_rows):
    headings = [(r["provision"], r["level"], r["heading"]) for r in financial_rows[:4]]
    assert headings == [("1", 1, "GENERAL PRINCIPLES"), ("1.1", 2, "Scope"), ("1.2", 2, "Objectives"), ("1.3", 2, None)]
    assert "Objectives" not in by_id(financial_rows, "1.1")["text"].splitlines()


def test_financial_appendix_takes_its_title_from_the_next_line(financial_rows):
    a = by_id(financial_rows, "Appendix 3")
    assert (a["part"], a["heading"]) == ("appendix", "CAPITAL EXPENDITURE LIMIT")


def test_numbered_and_financial_footers_are_left_out(numbered_rows, financial_rows):
    text = "\n".join(r["text"] or "" for r in numbered_rows + financial_rows)
    assert "Internationale de l" not in text
    assert "2023 Formula 1 Technical Regulations" not in text
    assert "Formula 1 Financial Regulations 2" not in text


def test_cover_dates_with_typos():
    from f1data.fia.articles.layout import published_on
    assert published_on("PUBLISHED ON 16 August2022") == date(2022, 8, 16)
    assert published_on("PUBLISHED ON 22 FEBRARY 2023") == date(2023, 2, 22)


def test_numbered_space_in_a_number_needs_its_small_size():
    line = _numbered_line(("3.1. 2 cars must", 11.0, False))
    assert _read(numbered, None, line)[0] == "3.1"


def test_a_document_cites_itself_by_name():
    text = "comply with Article 3 of the Technical Regulations and Article 2.2 of the Sporting Regulations"
    assert numbered.cites(text, "2023 FORMULA 1 TECHNICAL REGULATIONS") == ["3"]
    assert numbered.cites(text, "2026 FORMULA 1 POWER UNIT TECHNICAL REGULATIONS") == []
    assert financial.cites("Article 6.24 of the Financial Regulations", "FORMULA 1 FINANCIAL REGULATIONS") == ["6.24"]


def test_financial_cover_isnt_classic():
    first_page = "2021 FORMULA ONE FINANCIAL REGULATIONS\nPUBLISHED ON 30 APRIL 2021\nISSUE 9"
    assert layout_of(first_page) is financial


def test_financial_bold_sentence_isnt_a_caption():
    from f1data.fia.articles.pdf import Line, Span
    line = Line(1, 70.0, 110.0, [Span("The Cost Cap shall not apply.", 1, 70.0, 110.0, "Arial-Bold", 11.0, True, "#000000", False)])
    assert not financial.captions_next(line)
    line = Line(1, 70.0, 110.0, [Span("Objectives", 1, 70.0, 110.0, "Arial-Bold", 11.0, True, "#000000", False)])
    assert financial.captions_next(line)


def test_a_sentence_naming_the_fia_isnt_a_footer():
    assert not classic.FOOTER.search("\u201cFIA\u201d means the F\u00e9d\u00e9ration Internationale de l\u2019Automobile.")
    assert classic.FOOTER.search("2 F\u00e9d\u00e9ration Internationale de l\u2019Automobile Issue 3")
    assert classic.FOOTER.search("2023 Formula 1 Technical Regulations 25/108 06 December 2023")


def test_a_number_split_by_a_space_joins_only_where_a_digit_was_struck():
    line = _styled(("1. 5 cars", False), (" may", True), (" start", False))
    assert line.in_force()[0].text == "1. 5 cars start"


def test_sectioned_minor_version_is_refused():
    from f1data.fia.articles.layout import ParseError
    first_page = "SECTION F: OPERATIONAL REGULATIONS\nVersion: Version 1.1\nStatus: Released\nDate: 11/12/2024"
    with pytest.raises(ParseError):
        sectioned.cover(first_page)
