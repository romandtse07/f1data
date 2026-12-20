"""FIA regulation PDFs as provisions: one row per numbered article, with the style that carries meaning kept.

A regulation's layout is told from its first page; each layout has its own module
(classic: Sporting up to 2025; numbered: Technical up to 2025; financial: Financial up to 2025;
sectioned: 2026 on, one PDF per section). A PDF in none
raises UnknownLayout rather than being read by the nearest one.

One row per provision: an article ("54", "B1"), a numbered sub-article ("54.3", "B1.1",
"B1.1.1") or an appendix, in document order. Points ("a)", "b.") stay in their sub-article's
text. Columns, besides the document's own (cover) and where the provision sits:
- text: what's in force: struck-through text, governance lines and non-binding comments left out;
- deleted_text: struck-through text, deleted in this issue; deleted is true when the number itself is struck;
- governance, reference_notes, comments: the text in those colours (sectioned layout);
- changed: any text marked changed (pink) or struck;
- cites: provision numbers its text refers to, as written ("54.3d", "B5.15.2a", "C4.6b");
- spans: every run of one font, size, colour and strike, with page and position, for anything the columns miss.

    document = "fia/regulations/year=2026/2026-10-19_fia_2026_..._iss_09_-_2026-10-01.pdf"
    write_parquet(to_table(parse(path, document=document)), Path(root) / lake_name_of(document))

Each PDF gets its own lake file, fia/regulation_provisions/year=<season>/<PDF's name>.parquet, written
once. A PDF in no known layout gets an empty one (empty_table), so it isn't fetched again every run.
"""
import hashlib
import logging
import re
from dataclasses import dataclass, field, replace
from datetime import date
from pathlib import Path

import pyarrow as pa

from f1data.fia import PROVISIONS_ENDPOINT, SOURCE
from f1data.fia.articles import classic, financial, numbered, sectioned
from f1data.fia.articles.layout import Cover, Heading, ParseError
from f1data.fia.articles.pdf import Line, Span, first_page_text, read_lines
from f1data.lake import lake_name

log = logging.getLogger(__name__)

ENDPOINT = PROVISIONS_ENDPOINT
LAYOUTS = (classic, sectioned, numbered, financial)
# Text in these roles isn't regulation text in force.
_NOT_TEXT = {"governance", "comment"}
# A colour within this RGB distance of a palette colour takes its role.
_COLOUR_TOLERANCE = 40
_PUBLISHED = re.compile(r"^(\d{4}-\d\d-\d\d)_")
_REGULATION = re.compile(r"^fia/regulations/year=(\d{4})/([^/]+)\.pdf$")

_SPAN = pa.struct([
    ("page", pa.int16()),
    ("top", pa.float32()),
    ("x0", pa.float32()),
    ("text", pa.string()),
    ("font", pa.string()),
    ("size", pa.float32()),
    ("bold", pa.bool_()),
    ("colour", pa.string()),
    ("role", pa.string()),
    ("struck", pa.bool_()),
])
SCHEMA = pa.schema([
    # The PDF: its lake object, contents hash, layout and cover.
    ("document", pa.string()),
    ("sha256", pa.string()),
    ("published", pa.date32()),  # the listing's date, from the lake name
    ("layout", pa.string()),
    ("title", pa.string()),
    ("section", pa.string()),
    ("issue", pa.int16()),
    ("issue_date", pa.date32()),
    ("wmsc_approved", pa.date32()),
    ("convention", pa.string()),
    # The provision.
    ("ordinal", pa.int32()),
    ("provision", pa.string()),
    ("occurrence", pa.int16()),  # 1, or 2+ for a number the document repeats
    ("parent", pa.string()),
    ("level", pa.int8()),
    ("part", pa.string()),
    ("heading", pa.string()),
    ("text", pa.string()),
    ("deleted", pa.bool_()),
    ("deleted_text", pa.string()),
    ("governance", pa.string()),
    ("reference_notes", pa.string()),
    ("comments", pa.string()),
    ("changed", pa.bool_()),
    ("cites", pa.list_(pa.string())),
    ("page_first", pa.int16()),
    ("page_last", pa.int16()),
    ("spans", pa.list_(_SPAN)),
])


class UnknownLayout(ValueError):
    """The PDF's first page matches no known layout."""


@dataclass
class _Provision:
    heading: Heading
    deleted: bool  # its number is struck through
    lines: list[tuple[Line, int]] = field(default_factory=list)  # each line, and how many leading characters to skip


def layout_of(first_page: str):
    """The layout module whose first page this is. UnknownLayout if none."""
    found = [layout for layout in LAYOUTS if layout.matches(first_page)]
    if len(found) != 1:
        raise UnknownLayout(f"page 1 matches {len(found)} known layouts; starts {first_page[:120]!r}")
    return found[0]


def parse(path: Path | str, *, document: str) -> list[dict]:
    """The provisions of the regulation PDF at `path`, as SCHEMA rows. `document` is its lake object name.

    UnknownLayout if the layout isn't known; ParseError if it is but can't be read (no cover date,
    no provision found); ValueError if `document` doesn't carry the listing's date.
    """
    path = Path(path)
    m = _PUBLISHED.match(document.rsplit("/", 1)[-1])
    if not m:
        raise ValueError(f"{document!r} doesn't start with the listing's date (YYYY-MM-DD_)")
    published = date.fromisoformat(m.group(1))

    first_page = first_page_text(path)
    layout = layout_of(first_page)
    cov = layout.cover(first_page)
    lines = read_lines(path, top=layout.BAND[0], bottom=layout.BAND[1], footer=layout.FOOTER)

    provisions = _assemble(layout, cov, lines)
    if not provisions:
        raise ParseError(f"{document}: no provisions found in the {layout.NAME} layout")
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    doc = {
        "document": document, "sha256": sha, "published": published, "layout": layout.NAME,
        "title": cov.title, "section": cov.section, "issue": cov.issue, "issue_date": cov.issue_date,
        "wmsc_approved": cov.wmsc_approved, "convention": cov.convention,
    }
    seen: dict[str, int] = {}
    rows = []
    for ordinal, p in enumerate(provisions, 1):
        seen[p.heading.provision] = seen.get(p.heading.provision, 0) + 1
        rows.append({**doc, **_row(layout, cov, p, ordinal, seen[p.heading.provision])})
    return rows


def to_table(rows: list[dict]) -> pa.Table:
    return pa.Table.from_pylist(rows, schema=SCHEMA)


def empty_table() -> pa.Table:
    """No rows, SCHEMA's columns: written for a PDF in no known layout."""
    return SCHEMA.empty_table()


def lake_name_of(document: str) -> str:
    """fia/regulation_provisions/year=<season>/<PDF's name>.parquet for a regulation PDF in the lake."""
    m = _REGULATION.match(document)
    if not m:
        raise ValueError(f"not a regulation PDF in the lake (fia/regulations/year=YYYY/<name>.pdf): {document!r}")
    return lake_name(SOURCE, ENDPOINT, int(m.group(1)), file_name=f"{m.group(2)}.parquet")


def _assemble(layout, cov: Cover, lines: list[Line]) -> list[_Provision]:
    provisions: list[_Provision] = []
    started = in_appendix = False
    captions: list[Line] = []  # waiting for the provision they head
    for line in lines:
        if not started:
            started = layout.starts_body(line, cov.section)
            if not started:
                continue
        h, deleted = _heading(layout, line, cov.section, in_appendix)
        if h is not None:
            in_appendix = in_appendix or h.part == "appendix"
            if captions and h.level > 1 and h.title is None:
                h = replace(h, title=" ".join(c.text for c in captions))
                provisions.append(_Provision(h, deleted, [(c, len(c.text)) for c in captions]))
                provisions[-1].lines.append((line, h.consumed))
            else:
                if captions:
                    provisions[-1].lines.extend((c, 0) for c in captions)
                provisions.append(_Provision(h, deleted, [(line, h.consumed)]))
            captions = []
        elif not in_appendix and layout.captions_next(line):
            captions.append(line)
        elif provisions:
            current = provisions[-1]
            # Bold lines with text under them aren't captions.
            current.lines.extend((c, 0) for c in captions)
            captions = []
            # An appendix heading without a title takes the bold line under it.
            if current.heading.title is None and current.heading.part == "appendix" and len(current.lines) == 1 \
                    and line.starts_bold():
                current.heading = replace(current.heading, title=line.in_force()[0].text or line.text)
                current.lines.append((line, len(line.text)))
            elif _continues_title(layout, current, line):
                title = line.in_force()[0].text
                current.heading = replace(current.heading, title=f"{current.heading.title} {title}".strip())
                current.lines.append((line, len(line.text)))
            else:
                current.lines.append((line, 0))
    if provisions:
        provisions[-1].lines.extend((c, 0) for c in captions)
    return provisions


def _continues_title(layout, current: _Provision, line: Line) -> bool:
    """Whether `line` is more of the title of the heading just above it."""
    return (
        layout.TITLE_SIZE is not None
        and current.heading.title is not None
        and all(skip >= len(above.text) for above, skip in current.lines)
        and line.starts_bold()
        and line.size >= layout.TITLE_SIZE
        and abs(line.size - current.lines[0][0].size) < 0.5
    )


def _heading(layout, line: Line, section: str | None, in_appendix: bool) -> tuple[Heading | None, bool]:
    """The heading `line` starts, if any, and whether it's deleted.

    A renumbered or retitled heading has both versions on its line, the old one struck: "5.5" struck to
    "5.4" reads "5.54". It's the one in force that counts; only a heading with none is read as deleted.
    """
    if not any(s.struck and s.text.strip() for s in line.spans):
        return layout.heading(line, section, in_appendix=in_appendix), False
    in_force, reach = line.in_force()
    h = layout.heading(in_force, section, in_appendix=in_appendix)
    if h is None:
        h = layout.heading(line, section, in_appendix=in_appendix)
        first = next(s for s in line.spans if s.text.strip())
        return h, h is not None and first.struck
    # A title takes the rest of the line; without one, what follows the number is text, struck or not.
    return replace(h, consumed=len(line.text) if h.title else reach[h.consumed - 1]), False


def _row(layout, cov: Cover, p: _Provision, ordinal: int, occurrence: int) -> dict:
    fields: dict[str, list[str]] = {"text": [], "deleted_text": [], "governance": [], "reference_notes": [], "comments": []}
    spans, changed = [], False
    for line, skip in p.lines:
        pieces: dict[str, list[str]] = {k: [] for k in fields}
        seen = 0
        for span in line.spans:
            role = _role(layout.PALETTE, span.colour)
            spans.append(_span_row(span, role))
            changed = changed or role == "changed" or span.struck
            # Leading whitespace isn't counted in Line.text, so it isn't in `skip` either.
            text = span.text
            if seen == 0:
                text = text.lstrip()
            body = text[max(skip - seen, 0):]
            seen += len(text)
            if not body:
                continue
            if span.struck:
                pieces["deleted_text"].append(body)
            else:
                if role == "governance":
                    pieces["governance"].append(body)
                elif role == "comment":
                    pieces["comments"].append(body)
                if role == "reference":
                    pieces["reference_notes"].append(body)
                if role not in _NOT_TEXT:
                    pieces["text"].append(body)
        for k, v in pieces.items():
            joined = " ".join("".join(v).split())
            if joined:
                fields[k].append(joined)
    text = {k: "\n".join(v) or None for k, v in fields.items()}
    h = p.heading
    pages = [s["page"] for s in spans]
    return {
        "ordinal": ordinal,
        "provision": h.provision,
        "occurrence": occurrence,
        "parent": _parent(h),
        "level": h.level,
        "part": h.part,
        "heading": h.title,
        **text,
        "deleted": p.deleted,
        "changed": changed,
        "cites": list(dict.fromkeys(layout.cites(text["text"] or "", cov.title))),
        "page_first": min(pages),
        "page_last": max(pages),
        "spans": spans,
    }


def _parent(h: Heading) -> str | None:
    if h.level == 1:
        return None
    return h.provision.rsplit(".", 1)[0]


def _role(palette: dict[str, str], colour: str) -> str:
    if colour in palette:
        return palette[colour]
    rgb = _rgb(colour)
    best = min(palette, key=lambda c: sum((a - b) ** 2 for a, b in zip(_rgb(c), rgb)))
    if sum((a - b) ** 2 for a, b in zip(_rgb(best), rgb)) <= _COLOUR_TOLERANCE ** 2:
        return palette[best]
    return "other"


def _rgb(colour: str) -> tuple[int, int, int]:
    return tuple(int(colour[i:i + 2], 16) for i in (1, 3, 5))


def _span_row(span: Span, role: str) -> dict:
    return {
        "page": span.page, "top": span.top, "x0": span.x0, "text": span.text, "font": span.font,
        "size": span.size, "bold": span.bold, "colour": span.colour, "role": role, "struck": span.struck,
    }
