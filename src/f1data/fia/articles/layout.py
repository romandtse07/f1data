"""What every regulation layout module gives the assembler (f1data.fia.articles)."""
import re
from dataclasses import dataclass
from datetime import date
from typing import Protocol

from f1data.fia.articles.pdf import Line


class ParseError(ValueError):
    """A PDF in a known layout that the parser can't read: the same every time it's tried."""


@dataclass(frozen=True)
class Cover:
    """A regulation's own account of itself, from its first page."""
    title: str
    section: str | None        # "B" from 2026's "SECTION B: SPORTING REGULATIONS"; None before
    issue: int
    issue_date: date
    wmsc_approved: date | None  # printed from 2026 only
    convention: str             # the colour key, as printed


@dataclass(frozen=True)
class Heading:
    provision: str        # "54.3", "B5.15.2", "Appendix 1", "Appendix B1"
    level: int            # 1 article or appendix, 2 and 3 below it
    part: str             # "body" or "appendix"
    title: str | None
    # How many characters of the line the number and title take; the rest is the provision's text.
    consumed: int


class Layout(Protocol):
    NAME: str
    BAND: tuple[float, float]           # body lines lie between these, in points from the top
    FOOTER: re.Pattern                  # a footer line, which may sit inside BAND
    PALETTE: dict[str, str]             # "#rrggbb" -> role
    TITLE_SIZE: float | None            # a title this big goes on in a bold line of its size; None if they don't

    def matches(self, first_page: str) -> bool: ...
    def cover(self, first_page: str) -> Cover: ...
    def heading(self, line: Line, section: str | None, *, in_appendix: bool) -> Heading | None: ...
    def starts_body(self, line: Line, section: str | None) -> bool: ...
    def captions_next(self, line: Line) -> bool: ...  # it's the heading of the provision under it
    def cites(self, text: str, title: str | None = None) -> list[str]: ...  # title: the document's, from its cover


_TOC_PAGE = re.compile(r"\s\d{1,3}$")
# A word after a number that makes it a count ("100 laps"); the words a citation is followed by aren't.
_COUNTED = re.compile(r"\s+(?!(?:of|and|or|to|in|shall|will|must|may|apply|applies|is|are|above|below|respectively)\b)[a-z]")


def counts_something(text: str, end: int) -> bool:
    """Whether the number ending at `end` is followed by a word it counts: "Articles 3.2 and 100 laps"."""
    return bool(_COUNTED.match(text, end))


_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
# One cover has no space ("16 August2022"), another misspells the month ("22 FEBRARY 2023").
_PUBLISHED = re.compile(r"^PUBLISHED ON (\d{1,2}) ?([A-Z]{3})[A-Z]* ?(\d{4})\b", re.MULTILINE | re.IGNORECASE)


def published_on(first_page: str) -> date:
    """The date of a cover's "PUBLISHED ON 30 APRIL 2024"."""
    m = _PUBLISHED.search(first_page)
    if not m:
        raise ParseError("no 'PUBLISHED ON <date>' on page 1")
    day, month, year = m.groups()
    try:
        return date(int(year), _MONTHS.index(month.lower()) + 1, int(day))
    except ValueError as e:
        raise ParseError(f"cover date {m.group(0)!r}: {e}") from e


# Between cited numbers: "and", "or", "to", or a comma before another number.
_SEP = r"(?:,\s*(?:or\s+|and\s+)?|,?\s+(?:and|or|to)\s+)(?=\d)"
_ELSEWHERE = re.compile(
    r"\s*of\s+(?:the\s+)?(?:FIA\s+)?(?:F1\s+|Formula (?:1|One)\s+)?"
    r"(?P<document>Code|International Sporting Code|ISC|Technical|Sporting|Financial|Appendix|FIA|Statutes|Judicial)")
_OWN = re.compile(r"\b(Technical|Sporting|Financial) REGULATIONS\b", re.IGNORECASE)


def number_patterns(*, levels: int) -> tuple[re.Pattern, re.Pattern]:
    """For cites_in: a citation ("Articles 3.2.1, 4.1(q) and 5") and one number in it, up to `levels` deep."""
    number = rf"\d{{1,2}}(?:\.\d{{1,2}}){{0,{levels - 1}}}(?!\d)(?!\.\d)"
    item = rf"{number}(?:\s?\(?[a-z]\))?(?:\s?\(?[ivx]+\))?"
    return (re.compile(rf"\bArticle(s?)\s+({item}(?:{_SEP}{item})*)"),
            re.compile(rf"({number})(?:\s?\(?([a-z])\))?(?:\s?\(?[ivx]+\))?"))


def cites_in(text: str, patterns: tuple[re.Pattern, re.Pattern], title: str | None = None) -> list[str]:
    """Numbers cited after "Article(s)", as "4.1q", leaving out lists that end "of the <another document>".

    A document whose cover `title` is "... TECHNICAL REGULATIONS" cites itself as "the Technical Regulations";
    a Power Unit one doesn't: there it's the other document.
    """
    own = _OWN.search(title or "")
    own = own.group(1).lower() if own and "POWER UNIT" not in title.upper() else None
    citation, one_number = patterns
    found = []
    for m in citation.finditer(text):
        elsewhere = _ELSEWHERE.match(text, m.end())
        if elsewhere and elsewhere.group("document").lower() != own:
            continue
        for i, one in enumerate(one_number.finditer(m.group(2))):
            # Later in a list a whole number may count something: "Article 48 and 3 grid places".
            if i and "." not in one.group(1) and (not m.group(1) or counts_something(text, m.start(2) + one.end())):
                break
            found.append(one.group(1) + (one.group(2) or ""))
    return found


def ends_with_page_number(text: str) -> bool:
    """A contents line: "ARTICLE B1: ORGANISATION OF A COMPETITION 4"."""
    return bool(_TOC_PAGE.search(text))


def between(text: str, start: str, end: str) -> str:
    """The lines of `text` after the line starting `start`, up to the line starting `end`; "" if `start` is missing."""
    out, inside = [], False
    for line in text.splitlines():
        if inside and line.strip().upper().startswith(end.upper()):
            break
        if inside:
            out.append(line.strip())
        elif line.strip().upper().startswith(start.upper()):
            inside = True
    return "\n".join(out)
