"""The single-document layout, before the 2026 regulations were split into sections.

Checked 2026-12-16 on the 2024 and 2025 Sporting Regulations (excerpt in tests/fia/fixtures):
- page 1: "2025 FORMULA ONE SPORTING REGULATIONS", "PUBLISHED ON 30 APRIL 2025", "Issue 5",
  a colour key ("Convention:") and the contents;
- articles: "48) FALSE START" in bold at the left margin; below them "48.1" in small bold in
  the margin, its text on the same line; points "a)", "i)" are plain text;
- appendices: "APPENDIX 1" in bold, centred, its title on the next line, then their own numbering;
- pink is a change since the last issue; dark red (appendix 9) marks changes agreed for later years.

The FIA sometimes numbers two articles alike (2025 issue 5 has two 23.6); both are kept.
"""
import re
from datetime import datetime

from f1data.fia.articles.layout import Cover, Heading, ParseError, between, counts_something, ends_with_page_number
from f1data.fia.articles.pdf import Line

NAME = "classic"
# No lower limit: the footer is lower on some pages than on others, and the body of some issues reaches
# past its higher place, so it's told by its text alone.
BAND = (35.0, float("inf"))
FOOTER = re.compile(
    r"^\d{4} Formula (?:1|One) (?:Sporting|Technical|Financial) Regulations\b"
    # "©2023 Fédération Internationale de l’Automobile Issue 8", not a sentence that names the FIA.
    r"|(?:©\s*|^)\d{1,4}\s*Fédération Internationale de l.Automobile", re.IGNORECASE)
PALETTE = {
    "#000000": "text",
    "#ff00ff": "changed",
    "#c00000": "later_change",
}
TITLE_SIZE = None
# Numbers in the margin start left of this; body text is indented past it.
_MARGIN = 80.0

# Not the Financial Regulations, which have a layout of their own.
_TITLE = re.compile(r"^(\d{4} FORMULA ONE (?![A-Z ]*FINANCIAL)[A-Z ]+REGULATIONS)$", re.MULTILINE)
# The month is in capitals or not: "30 APRIL 2025", "25 October 2023".
_PUBLISHED = re.compile(r"^PUBLISHED ON (\d{1,2} [A-Za-z]+ \d{4})\b", re.MULTILINE)
# On a line of its own or after the date, "Issue 9" or "ISSUE 5" (2022 and 2023 covers do either).
_ISSUE = re.compile(r"^(?:PUBLISHED ON .*\s)?ISSUE (\d{1,3})$", re.MULTILINE | re.IGNORECASE)
_ARTICLE = re.compile(r"^(\d{1,3})\)\s*([A-Z].*)$")
_SUB = re.compile(r"^(\d{1,3}\.\d{1,3})$")
_APPENDIX = re.compile(r"^APPENDIX (\d{1,2})\b\s*(.*)$")
# "Article 54.3d)", "Articles 54.3a), 54.3b), or 54.3c)", "Article 23.6 a)", "Article 48"; not "Article 12 of the Code".
# One cited number: "54.3", "54.3d)", "23.6 a)", or a whole article "48".
_ITEM = r"\d{1,3}(?:\.\d{1,3})?(?!\d)(?!\.\d)(?:\s?[a-z]\))?(?:\s?[ivx]+\))?"
# Between items: "and", "or", "to", or a comma before another number.
_SEP = r"(?:,\s*(?:or\s+|and\s+)?|,?\s+(?:and|or|to)\s+)(?=\d)"
_CITATION = re.compile(rf"\bArticle(s?)\s+({_ITEM}(?:{_SEP}{_ITEM})*)")
_ONE = re.compile(r"(\d{1,3}(?:\.\d{1,3})?)(?:\s?([a-z])\))?")
_ELSEWHERE = re.compile(r"\s*of\s+(?:the\s+)?(?:Code|International Sporting Code|ISC|Technical|Financial|Appendix|FIA)")


def matches(first_page: str) -> bool:
    return bool(_TITLE.search(first_page) and _ISSUE.search(first_page))


def cover(first_page: str) -> Cover:
    published = _PUBLISHED.search(first_page)
    if not published:
        raise ParseError("no 'PUBLISHED ON <date>' on page 1")
    return Cover(
        title=_TITLE.search(first_page).group(1),
        section=None,
        issue=int(_ISSUE.search(first_page).group(1)),
        issue_date=_date(published.group(1)),
        wmsc_approved=None,
        convention=between(first_page, "Convention:", "ART CONTENTS"),
    )


def starts_body(line: Line, section: str | None) -> bool:
    m = _ARTICLE.match(line.text)
    return bool(m and m.group(1) == "1" and line.starts_bold() and line.x0 < _MARGIN
                and not ends_with_page_number(line.text))


def heading(line: Line, section: str | None, *, in_appendix: bool) -> Heading | None:
    if not line.starts_bold():
        return None
    text = line.text
    m = _APPENDIX.match(text)
    if m:
        return Heading(f"Appendix {m.group(1)}", 1, "appendix", m.group(2) or None, len(text))
    if in_appendix or line.x0 >= _MARGIN:
        return None
    m = _ARTICLE.match(text)
    if m:
        return Heading(m.group(1), 1, "body", m.group(2).strip(), len(text))
    if _SUB.match(line.first_word):
        return Heading(line.first_word, 2, "body", None, len(line.first_word))
    return None


def captions_next(line: Line) -> bool:
    return False


def cites(text: str, title: str | None = None) -> list[str]:
    # "of the Code" after a list covers the whole list: "Articles 3.2 and 12.1 of the Code" cites neither here.
    found = []
    for m in _CITATION.finditer(text):
        if _ELSEWHERE.match(text, m.end()):
            continue
        plural = bool(m.group(1))
        for i, one in enumerate(_ONE.finditer(m.group(2))):
            # A whole number later in a list is an article only after "Articles", and not when it
            # counts something: "Article 48 and 3 grid places", "Articles 3.2 and 100 laps".
            if i and "." not in one.group(1) and (not plural or counts_something(text, m.start(2) + one.end())):
                break
            found.append(one.group(1) + (one.group(2) or ""))
    return found


def _date(text: str):
    try:
        return datetime.strptime(text.title(), "%d %B %Y").date()
    except ValueError as e:
        raise ParseError(f"cover date {text!r}: {e}") from e
