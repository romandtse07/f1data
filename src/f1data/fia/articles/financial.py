"""The layout of the Financial Regulations before they became sections D and E.

Checked 2026-12-20 on every one in the lake: F1 Teams issues 9 to 25, Power Unit Manufacturers issues
1 to 8, and the first issues of 2026's sections D and E, still in this layout (excerpt in tests/fia/fixtures):
- page 1: "FORMULA 1 FINANCIAL REGULATIONS" (with or without a year, "FIA" or "POWER UNIT"),
  "PUBLISHED ON 30 APRIL 2024", "ISSUE 20" and the contents; no colour key;
- "1. GENERAL PRINCIPLES" in bold in the margin, then "1.1" in the margin, not bold, its text on the same
  line; section D numbers some points "4.4.1", indented; points "(a)", "(i)" are plain text;
- a bold line of its own above "1.2" ("Objectives") is its caption, and of those after it until the next:
  it's the heading of the first;
- appendices: "APPENDIX 1" in bold, centred, its title on the next line; "APPENDIX" when there's only one.
"""
import re

from f1data.fia.articles.layout import Cover, Heading, ParseError, cites_in, number_patterns, published_on
from f1data.fia.articles.pdf import Line

NAME = "financial"
BAND = (0.0, float("inf"))
FOOTER = re.compile(
    r"^(?:\d{4} )?(?:FIA )?(?:\d{4} )?Formula (?:1|One) (?:Power Unit )?Financial Regulations\b"
    r"|^\d{1,3} \d{1,2} [A-Z][a-z]+ \d{4}$|^Issue \d{1,3}$|Fédération Internationale de l.Automobile", re.IGNORECASE)
PALETTE = {"#000000": "text", "#0000ff": "text", "#0070c0": "text"}
TITLE_SIZE = None
# Numbers in the margin start left of this; text is indented past it, and captions and "4.4.1" with it.
_MARGIN = 100.0
_INDENT = 135.0

_TITLE = re.compile(r"^((?:FIA )?(?:\d{4} )?(?:FIA )?FORMULA (?:1|ONE) (?:POWER UNIT )?FINANCIAL REGULATIONS\b.*)$", re.MULTILINE)
_ISSUE = re.compile(r"^ISSUE (\d{1,3})$", re.MULTILINE | re.IGNORECASE)
_ARTICLE = re.compile(r"^(\d{1,2})\. ?([A-Z].+)$")
_APPENDIX = re.compile(r"^APPENDIX(?: (\d{1,2}))?$")
_SUB = re.compile(r"^\d{1,2}\.\d{1,2}$")
_SUB_SUB = re.compile(r"^\d{1,2}\.\d{1,2}\.\d{1,2}$")
_NUMBERS = number_patterns(levels=3)


def matches(first_page: str) -> bool:
    return bool(_TITLE.search(first_page) and _ISSUE.search(first_page))


def cover(first_page: str) -> Cover:
    # The title can take two lines: "... REGULATIONS FOR POWER", "UNIT MANUFACTURERS".
    title = re.split(r"\nPUBLISHED ON\b", first_page[_TITLE.search(first_page).start():], maxsplit=1, flags=re.IGNORECASE)
    if len(title) < 2:
        raise ParseError("no 'PUBLISHED ON <date>' on page 1")
    return Cover(
        title=" ".join(title[0].split()),
        section=None,
        issue=int(_ISSUE.search(first_page).group(1)),
        issue_date=published_on(first_page),
        wmsc_approved=None,
        convention="",
    )


def starts_body(line: Line, section: str | None) -> bool:
    # The contents aren't bold.
    h = heading(line, section, in_appendix=False)
    return h is not None and h.level == 1 and h.part == "body"


def heading(line: Line, section: str | None, *, in_appendix: bool) -> Heading | None:
    text = line.text
    if line.starts_bold():
        m = _APPENDIX.match(text)
        if m:
            return Heading(" ".join(filter(None, ("Appendix", m.group(1)))), 1, "appendix", None, len(text))
        m = _ARTICLE.match(text)
        if m and not in_appendix and line.x0 < _MARGIN:
            return Heading(m.group(1), 1, "body", m.group(2).strip(), len(text))
        return None
    if in_appendix:
        return None
    if line.x0 < _MARGIN and _SUB.match(line.first_word):
        return Heading(line.first_word, 2, "body", None, len(line.first_word))
    if line.x0 < _INDENT and _SUB_SUB.match(line.first_word):
        return Heading(line.first_word, 3, "body", None, len(line.first_word))
    return None


def captions_next(line: Line) -> bool:
    # A bold sentence is text, not a caption.
    return _MARGIN <= line.x0 < _INDENT and all(s.bold for s in line.spans if s.text.strip()) \
        and not line.text.rstrip().endswith((".", ":", ";"))


def cites(text: str, title: str | None = None) -> list[str]:
    return cites_in(text, _NUMBERS, title)
