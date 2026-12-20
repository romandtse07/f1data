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

    def matches(self, first_page: str) -> bool: ...
    def cover(self, first_page: str) -> Cover: ...
    def heading(self, line: Line, section: str | None, *, in_appendix: bool) -> Heading | None: ...
    def starts_body(self, line: Line, section: str | None) -> bool: ...
    def cites(self, text: str) -> list[str]: ...


_TOC_PAGE = re.compile(r"\s\d{1,3}$")
# A word after a number that makes it a count ("100 laps"); the words a citation is followed by aren't.
_COUNTED = re.compile(r"\s+(?!(?:of|and|or|to|in|shall|will|must|may|apply|applies|is|are|above|below|respectively)\b)[a-z]")


def counts_something(text: str, end: int) -> bool:
    """Whether the number ending at `end` is followed by a word it counts: "Articles 3.2 and 100 laps"."""
    return bool(_COUNTED.match(text, end))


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
