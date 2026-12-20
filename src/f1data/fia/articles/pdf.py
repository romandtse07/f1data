"""Read a regulation PDF as styled lines: each line's text in runs ("spans") of one font, size, colour and strike.

The FIA marks meaning with style, so it's kept: pink is a change since the last issue,
struck-through text is deleted, and from 2026 red, orange and green mark governance,
references and non-binding comments. Strike-through is drawn as a horizontal line across
the glyphs' middles, not as a font property, so it's matched from the page's lines and thin
rectangles; table borders sit between rows and don't match.
"""
import re
from dataclasses import dataclass, field, replace
from itertools import groupby
from pathlib import Path

import pdfplumber

# A gap wider than this share of the font size between two glyphs is a space.
_SPACE_GAP = 0.15
# The footer is looked for below this share of the page's height.
_FOOT = 0.88
# A strike line crosses a glyph within this band of its height, measured from the top.
_STRIKE_BAND = (0.3, 0.8)
# A provision number cut short at a dot, its last digits after a space.
_SPLIT_NUMBER = re.compile(r"[A-F]?\d{1,3}\.(?:\d{1,3}\.)?(?= \d)")
_LIGATURES = str.maketrans({"ﬀ": "ff", "ﬁ": "fi", "ﬂ": "fl", "ﬃ": "ffi", "ﬄ": "ffl", "\xa0": " "})


@dataclass(frozen=True)
class Span:
    text: str
    page: int     # physical page, from 1
    top: float    # points from the page's top
    x0: float
    font: str     # without the subset prefix: "Calibri-Bold", not "BCDHEE+Calibri-Bold"
    size: float
    bold: bool
    colour: str   # "#rrggbb"
    struck: bool


@dataclass
class Line:
    page: int
    top: float
    x0: float
    spans: list[Span] = field(default_factory=list)

    @property
    def text(self) -> str:
        return "".join(s.text for s in self.spans).strip()

    @property
    def first_word(self) -> str:
        return self.text.split(" ", 1)[0] if self.text else ""

    @property
    def size(self) -> float:
        """The font size it starts in."""
        return next((s.size for s in self.spans if s.text.strip()), 0.0)

    def in_force(self) -> tuple["Line", list[int]]:
        """This line without its struck-through text, starting where the whole line does.

        Also, for each character of its text, how many characters of the whole line's text reach it.
        """
        kept: list[tuple[str, int, Span]] = []
        at = -len("".join(s.text for s in self.spans)) + len("".join(s.text for s in self.spans).lstrip())
        for span in self.spans:
            for c in span.text:
                at += 1
                if span.struck:
                    # A struck word leaves its space, so its neighbours don't join: "44.1 [50] 40 minutes".
                    if not c.isspace() or not kept or kept[-1][0].isspace():
                        continue
                elif c.isspace():
                    if not kept or kept[-1][0].isspace():
                        continue
                kept.append((c, at, span))
        # A digit may be replaced after a space: "C5.13.[8] 7" is C5.13.7.
        text = "".join(c for c, _, _ in kept)
        gap = _SPLIT_NUMBER.match(text)
        # Only where a struck digit was: "1. 5 cars" stays as it is.
        if gap and kept[gap.end()][1] - kept[gap.end() - 1][1] > 1:
            del kept[gap.end()]
        spans = [replace(span, text="".join(c for c, _, _ in run), struck=False)
                 for span, run in ((k, list(g)) for k, g in groupby(kept, key=lambda k: k[2]))]
        return Line(self.page, self.top, self.x0, spans), [at for _, at, _ in kept]

    def starts_bold(self) -> bool:
        first = next((s for s in self.spans if s.text.strip()), None)
        return first is not None and first.bold


def first_page_text(path: Path | str) -> str:
    """Page 1's plain text, where every layout names itself."""
    with pdfplumber.open(path) as pdf:
        # Some glyphs (ligatures) are drawn twice in the same place.
        return (pdf.pages[0].dedupe_chars().extract_text() or "").translate(_LIGATURES)


def read_lines(path: Path | str, *, top: float, bottom: float, footer: re.Pattern) -> list[Line]:
    """Every styled line between `top` and `bottom` points from the page's top, in reading order.

    Lines outside the band (running headers and footers) and white text (page decoration) are left out.
    So are lines at the foot of the page that `footer` matches: it can sit as high as the body reaches.
    """
    lines: list[Line] = []
    with pdfplumber.open(path) as pdf:
        for page in pdf.pages:
            strikes = _horizontal_rules(page)
            for raw in page.extract_text_lines(return_chars=True, strip=False):
                if raw["top"] < top or raw["top"] > bottom:
                    continue
                line = _line(raw["chars"], page.page_number, strikes)
                if line is None or not line.text or (raw["top"] > _FOOT * page.height and footer.search(line.text)):
                    continue
                lines.append(line)
            page.flush_cache()
    return lines


def colour_hex(colour) -> str | None:
    """"#rrggbb" from a pdfplumber colour: grey (1 value), RGB (3) or CMYK (4). None for patterns and the like."""
    if not isinstance(colour, (tuple, list)) or not all(isinstance(c, (int, float)) for c in colour):
        return None
    if len(colour) == 1:
        rgb = (colour[0],) * 3
    elif len(colour) == 3:
        rgb = tuple(colour)
    elif len(colour) == 4:
        c, m, y, k = colour
        rgb = ((1 - c) * (1 - k), (1 - m) * (1 - k), (1 - y) * (1 - k))
    else:
        return None
    return "#" + "".join(f"{round(min(max(v, 0), 1) * 255):02x}" for v in rgb)


def _horizontal_rules(page) -> list[tuple[float, float, float]]:
    """(y, x0, x1) of every horizontal line or rectangle thin enough to be one."""
    rules = []
    for obj in (*page.lines, *page.rects):
        if obj["bottom"] - obj["top"] < 2 and obj["x1"] - obj["x0"] > 2:
            rules.append(((obj["top"] + obj["bottom"]) / 2, obj["x0"], obj["x1"]))
    return rules


def _struck(char, rules) -> bool:
    height = char["bottom"] - char["top"]
    lo, hi = char["top"] + _STRIKE_BAND[0] * height, char["top"] + _STRIKE_BAND[1] * height
    mid_x = (char["x0"] + char["x1"]) / 2
    return any(lo <= y <= hi and x0 <= mid_x <= x1 for y, x0, x1 in rules)


def _line(chars, page_number: int, rules) -> Line | None:
    chars = sorted(chars, key=lambda c: c["x0"])
    line: Line | None = None
    placed = False
    prev = None
    for ch in chars:
        # Some glyphs (ligatures) are drawn twice in the same place.
        if prev is not None and ch["text"] == prev["text"] and abs(ch["x0"] - prev["x0"]) < 1 \
                and abs(ch["top"] - prev["top"]) < 1:
            continue
        colour = colour_hex(ch.get("non_stroking_color")) or "#000000"
        if colour == "#ffffff":
            continue
        text = ch["text"].translate(_LIGATURES)
        if (prev is not None and not text.isspace() and not prev["text"].isspace()
                and ch["x0"] - prev["x1"] > _SPACE_GAP * ch["size"]):
            text = " " + text
        prev = ch
        font = ch["fontname"].split("+", 1)[-1]
        span = Span(
            text=text, page=page_number, top=round(ch["top"], 1), x0=round(ch["x0"], 1), font=font,
            size=round(ch["size"], 1), bold="bold" in font.lower(), colour=colour, struck=_struck(ch, rules),
        )
        if line is None:
            line = Line(page_number, span.top, span.x0)
        # The line starts where its first visible glyph does, not at a leading space glyph.
        if not placed and not text.isspace():
            line.x0, placed = span.x0, True
        last = line.spans[-1] if line.spans else None
        if last and (last.font, last.size, last.colour, last.struck) == (span.font, span.size, span.colour, span.struck):
            line.spans[-1] = Span(last.text + span.text, last.page, last.top, last.x0, last.font, last.size,
                                  last.bold, last.colour, last.struck)
        else:
            line.spans.append(span)
    return line
