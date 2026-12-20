"""The layout of the Technical Regulations up to 2025, and of other "ARTICLE 1:" documents.

Checked 2026-12-20 on every one in the lake: Technical 2022 to 2025 and 2026 issue 8, Sporting 2022
issues 1 to 3, and the 2026 Power Unit Technical and Sporting Regulations (excerpt in tests/fia/fixtures):
- page 1: "2024 FORMULA 1 TECHNICAL REGULATIONS", "PUBLISHED ON 30 APRIL 2024", "Issue 6", a colour key
  ("Convention:", its colours differ between issues) and the contents, which run over several pages;
- "ARTICLE 3: AERODYNAMIC COMPONENTS", larger than its line in the contents; "3.1 Definitions" in bold,
  then "3.1.1" in the margin, its text (sometimes a short title) on the same line; a few numbers aren't bold;
- appendices: "APPENDIX 1: REGULATION VOLUMES", or "APPENDIX 2" centred with its title on the next line,
  then their own numbering;
- green is a non-binding comment, pink a change; 2026 issue 8 marks its new articles in blue.
"""
import re

from f1data.fia.articles.layout import Cover, Heading, between, cites_in, number_patterns, published_on
from f1data.fia.articles.pdf import Line

NAME = "numbered"
BAND = (0.0, float("inf"))
FOOTER = re.compile(
    r"^\d{4} Formula 1 (?:Power Unit )?(?:Technical|Sporting) Regulations\b.*\d{4}$"
    r"|(?:©\s*|^)\d{1,4}\s*Fédération Internationale de l.Automobile", re.IGNORECASE)
PALETTE = {
    "#000000": "text",
    "#bfbfbf": "text",
    "#ff00ff": "changed",
    "#ff33cc": "changed",
    "#ff99ff": "changed",
    "#0070c0": "changed",
    "#00b050": "comment",
}
# A title at least this big can go on in the next line.
TITLE_SIZE = 11.5
# Article and appendix titles are at least this big; their lines in the contents aren't.
_ARTICLE_SIZE = 13.0
_SUB_SIZE = 10.5
# "3.1.1" is at most this, its text bigger. A few are indented instead of in the margin.
_NUMBER_SIZE = 9.5
_MARGIN = 80.0
_INDENT = 140.0

_TITLE = re.compile(r"^(\d{4} FORMULA 1 (?:POWER UNIT )?(?:TECHNICAL|SPORTING) REGULATIONS)$", re.MULTILINE)
_ISSUE = re.compile(r"^ISSUE (\d{1,3})$", re.MULTILINE | re.IGNORECASE)
_ARTICLE = re.compile(r"^ARTICLE (\d{1,2}) ?: ?(.+)$")
_APPENDIX = re.compile(r"^APPENDIX (\d{1,2})(?: ?: ?(.+))?$")
_SUB = re.compile(r"^(\d{1,2}\.\d{1,2})\.?$")
# "15.1. 8" is 15.1.8.
_SUB_SUB = re.compile(r"^(\d{1,2}\.\d{1,2}\.) ?(\d{1,2})\b\.?")
_NUMBERS = number_patterns(levels=3)


def matches(first_page: str) -> bool:
    return bool(_TITLE.search(first_page) and _ISSUE.search(first_page))


def cover(first_page: str) -> Cover:
    return Cover(
        title=_TITLE.search(first_page).group(1),
        section=None,
        issue=int(_ISSUE.search(first_page).group(1)),
        issue_date=published_on(first_page),
        wmsc_approved=None,
        convention=between(first_page, "Convention:", "CONTENTS"),
    )


def starts_body(line: Line, section: str | None) -> bool:
    h = heading(line, section, in_appendix=False)
    return h is not None and h.level == 1 and h.part == "body"


def heading(line: Line, section: str | None, *, in_appendix: bool) -> Heading | None:
    text = line.text
    if line.starts_bold() and line.size >= _ARTICLE_SIZE:
        m = _APPENDIX.match(text)
        if m:
            return Heading(f"Appendix {m.group(1)}", 1, "appendix", m.group(2), len(text))
        m = _ARTICLE.match(text)
        if m and not in_appendix:
            return Heading(m.group(1), 1, "body", m.group(2).strip(), len(text))
    if in_appendix or line.x0 >= (_INDENT if _small_number(line) else _MARGIN):
        return None
    m = _SUB_SUB.match(text)
    # "15.1. 8" only as a number in its own small size: "3.1. 2 cars" is 3.1 and its text.
    if m and (" " not in m.group(0) or _small_number(line)):
        return Heading(m.group(1) + m.group(2), 3, "body", None, m.end())
    m = _SUB.match(line.first_word)
    if m:
        title = text[len(line.first_word):].strip()
        if title and line.starts_bold() and line.size >= _SUB_SIZE:
            return Heading(m.group(1), 2, "body", title, len(text))
        return Heading(m.group(1), 2, "body", None, len(line.first_word))
    return None


def _small_number(line: Line) -> bool:
    """Whether it starts with "3.1.1" smaller than the text after it.

    Not so for a "3.1.1" that text wrapped at, or one in a table's first column.
    """
    spans = [s for s in line.spans if s.text.strip()]
    if len(spans) < 2 or not _SUB_SUB.fullmatch(spans[0].text.strip()):
        return False
    return spans[0].size <= _NUMBER_SIZE < spans[1].size


def captions_next(line: Line) -> bool:
    return False


def cites(text: str, title: str | None = None) -> list[str]:
    return cites_in(text, _NUMBERS, title)
