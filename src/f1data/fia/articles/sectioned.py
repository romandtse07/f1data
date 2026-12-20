"""The sectioned layout of the regulations from 2026 on: one PDF per section (A General, B Sporting, C Technical...).

Checked 2026-12-16 on Section B issue 09 for 2026 and issue 02 for 2027 (excerpt in tests/fia/fixtures):
- page 1: "SECTION B: SPORTING REGULATIONS", "Version: Issue 09", "Date: 01/10/2026",
  "WMSC approval date: 30/09/2026", a colour key ("CONVENTION:"), then the contents;
- "ARTICLE B1: ORGANISATION OF A COMPETITION" (issue 01 of 2026 writes "ARTICLE B1 : ..."), under it red governance lines
  ("Advisory Committee: SAC", "Governance: F1 Commission / WMSC");
- "B1.1 General Principles & Provisions" (bold, with a title), then "B1.1.1" in small bold in
  the margin, its text (sometimes a short title) on the same line; points "a.", "i." are plain text;
- appendices: "APPENDIX B1: DEFINITIONS";
- colour key: pink a change since the last issue, red governance, orange references to other
  FIA documents, green non-binding comments. Struck-through text is deleted, and a provision
  replaced whole appears twice under one number: the struck one, then the new one.

Citations read "Article B5.15.2a" or "B5.15.2(f)", and may point at other sections ("C4.6b");
a whole article is cited only after "Article" ("Article B1").
"""
import re
from datetime import datetime

from f1data.fia.articles.layout import Cover, Heading, ParseError, between, counts_something, ends_with_page_number
from f1data.fia.articles.pdf import Line

NAME = "sectioned"
BAND = (55.0, 780.0)
# Section F's footer is inside the band in some issues. Some write "Form ula".
FOOTER = re.compile(r"^\d{4} Form ?ula 1(?: Regulations)? ?[:-] ?\w")
PALETTE = {
    "#000000": "text",
    "#002d5f": "heading",
    "#ff00ff": "changed",
    "#b02418": "governance",
    "#ff9900": "reference",
    "#00b050": "comment",
    "#a6a6a6": "text",
}
TITLE_SIZE = None
_MARGIN = 50.0

_SECTION = re.compile(r"^SECTION ([A-F]) ?: (.+)$", re.MULTILINE)
# Section F's first issue is "Version: Version 1.0", issue 1; a "1.1" would need a number of its own.
_ISSUE = re.compile(r"^Version: (?:Issue|Version) (\d{1,3})(?:\.(\d))?$", re.MULTILINE)
_DATE = re.compile(r"^Date: (\d\d/\d\d/\d{4})$", re.MULTILINE)
_WMSC = re.compile(r"^WMSC approval date: (\d\d/\d\d/\d{4})$", re.MULTILINE)
_CITATION = re.compile(r"\b([A-F]\d{1,2}(?:\.\d{1,2}){1,2})(?:\(?([a-z])\)?)?(?![\w.]*\d)")
_REF = r"[A-F]\d{1,2}(?:\.\d{1,2}){0,2}(?:\(?[a-z]\)?)?"
_ARTICLES = re.compile(rf"\bArticle(s?)\s+({_REF}(?:(?:,\s*|,?\s+(?:and|or|to)\s+){_REF})*)")
_WHOLE = re.compile(r"[A-F]\d{1,2}")


def matches(first_page: str) -> bool:
    return bool(_SECTION.search(first_page) and _ISSUE.search(first_page))


def _issue(first_page: str) -> int:
    m = _ISSUE.search(first_page)
    if m.group(2) not in (None, "0"):
        raise ParseError(f"version {m.group(1)}.{m.group(2)}: no issue number for a minor version")
    return int(m.group(1))


def cover(first_page: str) -> Cover:
    # Some covers name the section twice ("SECTION B : SPORTING", "SECTION B: SPORTING REGULATIONS"): the fuller one.
    section = max(_SECTION.finditer(first_page), key=lambda m: len(m.group(2)))
    issue_date = _DATE.search(first_page)
    if not issue_date:
        raise ParseError("no 'Date: dd/mm/yyyy' on page 1")
    wmsc = _WMSC.search(first_page)
    return Cover(
        title=f"SECTION {section.group(1)}: {section.group(2).strip()}",
        section=section.group(1),
        issue=_issue(first_page),
        issue_date=_date(issue_date.group(1)),
        wmsc_approved=_date(wmsc.group(1)) if wmsc else None,
        convention=between(first_page, "CONVENTION:", "CONTENTS:"),
    )


def starts_body(line: Line, section: str | None) -> bool:
    # An article, never an appendix: a contents line that wraps ("APPENDIX A4: ENTRY FORM ... AND") has no page number.
    h = heading(line, section, in_appendix=False)
    return h is not None and h.level == 1 and h.part == "body" and not ends_with_page_number(line.text)


def heading(line: Line, section: str | None, *, in_appendix: bool) -> Heading | None:
    if not line.starts_bold() or line.x0 >= _MARGIN or not section:
        return None
    text = line.text
    m = re.match(rf"^APPENDIX ({section}\d{{1,2}}) ?: (.+)$", text)
    if m:
        return Heading(f"Appendix {m.group(1)}", 1, "appendix", m.group(2).strip(), len(text))
    if in_appendix:
        return None
    m = re.match(rf"^ARTICLE ({section}\d{{1,2}}) ?: (.+)$", text)
    if m:
        return Heading(m.group(1), 1, "body", m.group(2).strip(), len(text))
    m = re.match(rf"^({section}\d{{1,2}}\.\d{{1,2}}) (.+)$", text)
    if m and m.group(1) == line.first_word:
        return Heading(m.group(1), 2, "body", m.group(2).strip(), len(text))
    if re.fullmatch(rf"{section}\d{{1,2}}\.\d{{1,2}}\.\d{{1,2}}", line.first_word):
        return Heading(line.first_word, 3, "body", None, len(line.first_word))
    return None


def captions_next(line: Line) -> bool:
    return False


def cites(text: str, title: str | None = None) -> list[str]:
    found = [(m.start(), m.group(1) + (m.group(2) or "")) for m in _CITATION.finditer(text)]
    # A whole article only after "Article(s)": "Article B1", "Articles B1 and B2"; a bare "B1" may be anything.
    # Later in a list, only after "Articles" and not before a word: "Article A1 and F1 teams" cites A1.
    for m in _ARTICLES.finditer(text):
        plural = bool(m.group(1))
        for i, ref in enumerate(re.finditer(_REF, m.group(2))):
            if not _WHOLE.fullmatch(ref.group(0)):
                continue
            end = m.start(2) + ref.end()
            if i and (not plural or counts_something(text, end)):
                break
            found.append((m.start(2) + ref.start(), ref.group(0)))
    return [c for _, c in sorted(found)]


def _date(text: str):
    try:
        return datetime.strptime(text, "%d/%m/%Y").date()
    except ValueError as e:
        raise ParseError(f"cover date {text!r}: {e}") from e
