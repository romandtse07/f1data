from datetime import date

import pytest

from f1data.fia import regulations
from f1data.fia.regulations import Regulation, missing, parse_listing

# The shape of https://www.fia.com/regulation/category/110, cut down: season headings, a document
# listed both in the current list and under Archives, a non-PDF link, and a flat-list item (with a tag).
LISTING = """
<div class="view-grouping-header">2027 Regulations</div>
<a download href="/system/files/documents/fia_2027_f1_regulations_-_section_a.pdf">
  <div class="title">2027 F1 Regulations - <span>Section A</span></div>
  Published on <span class="date-display-single">01.12.26</span>
</a>
<div class="view-grouping-header">Archives</div>
<div class="view-grouping-header">2026</div>
<div class="view-grouping-header">Section B</div>
<a download href="/system/files/documents/fia%202026%20sporting%20iss.09.pdf">
  <div class="title">2026 Sporting Regulations</div>
  Published on <span class="date-display-single">19.10.26</span>
</a>
<a download href="/system/files/documents/fia_2027_f1_regulations_-_section_a.pdf">
  <div class="title">2027 F1 Regulations - Section A</div>
  Published on <span class="date-display-single">02.12.26</span>
</a>
<a download href="/system/files/documents/notes.docx">
  <div class="title">Not a PDF</div>
  Published on <span class="date-display-single">03.12.26</span>
</a>
<a download href="/system/files/documents/flat.pdf">
  <div class="tag">Archives</div>
  <div class="title">Flat list item</div>
  Published on <span class="date-display-single">04.12.26</span>
</a>
"""


def test_parse_listing():
    regs = parse_listing(LISTING)
    assert regs == [
        Regulation(2026, date(2026, 10, 19), "2026 Sporting Regulations",
                   "https://www.fia.com/system/files/documents/fia%202026%20sporting%20iss.09.pdf"),
        # Listed again under Archives with another date; the first sighting wins.
        Regulation(2027, date(2026, 12, 1), "2027 F1 Regulations - Section A",
                   "https://www.fia.com/system/files/documents/fia_2027_f1_regulations_-_section_a.pdf"),
    ]
    assert regs[0].file_name == "2026-10-19_fia_2026_sporting_iss.09.pdf"
    assert regs[0].lake_name == "fia/regulations/year=2026/2026-10-19_fia_2026_sporting_iss.09.pdf"
    assert regs[0].matches("fia 2026 sporting iss.09.pdf")
    assert regs[0].matches("fia%202026%20sporting%20iss.09.pdf")
    assert Regulation.from_dict(regs[0].to_dict()) == regs[0]


def test_missing_looks_under_every_year():
    regs = parse_listing(LISTING)
    lake = ["fia/regulations/year=2025/2026-10-19_fia_2026_sporting_iss.09.pdf"]
    assert missing(regs, lake) == regs[1:]


def test_year_heading_that_is_not_a_season_raises():
    with pytest.raises(ValueError, match="isn't a season heading"):
        parse_listing('<div class="view-grouping-header">2026 Archive</div>')


def test_empty_listing_raises():
    with pytest.raises(ValueError, match="no regulation PDFs"):
        parse_listing("<html></html>")


def test_shares_the_fia_client():
    from f1data.fia import client
    assert regulations.REQUEST_INTERVAL_S == client.REQUEST_INTERVAL_S == 20.0
    assert regulations.FiaRefusedError is client.FiaRefusedError
