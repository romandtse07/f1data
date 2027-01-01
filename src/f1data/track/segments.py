"""Split a MultiViewer track layout into corners, kinks and straights, from its geometry alone.

Every metre of the lap falls in exactly one segment, so per-lap analysis can sum them:

    segments = track_segments(json.loads(row["payload"]))   # row: a track_layout record
    table = segments_table(row)

Airflow writes them to bronze.track__segments, a native BigQuery table
rebuilt from all layouts each run; it isn't a lake table. Alongside it goes the smoothed
centerline the distances are measured along (centerline_table), to
bronze.track__centerline, so telemetry can be placed on the same scale.

MultiViewer's numbered corners decide which corners there are and their names; the
outline's curvature decides where each starts and ends. A bend nobody numbered is a kink if it
turns KINK_DEG or more, and otherwise part of the straight it is on. Whether a corner is taken flat
is a speed question for later models, not this one.

How (MultiViewer's outline is one real lap of position samples, in decimetres):
1. Clean: drop jitter (points under MIN_STEP_M apart) and trailing points that run past
   the start, so closing the loop doesn't double back.
2. Resample the closed loop every STEP_M and smooth it (Gaussian, SMOOTH_M or more for
   sparse outlines), then take the signed curvature from the heading.
3. Find the bends: stretches that curve one way, MIN_CURVATURE or more, and turn MIN_BEND_DEG.
   A numbered corner is in the bend its point is in, else the nearest one up to APEX_SEARCH_M away
   (SLIP_M has the exception). Its
   apex is that bend's tightest place nearer its point than the next corner's. Never simply the tightest
   place around: at Eau Rouge (Spa) that is the next corner's.
4. A corner grows from its apex while the line curves the same way, until it is as good as straight: under
   EXTENT_FRACTION of the apex's curvature and under STRAIGHT_CURVATURE. Two numbered corners in one bend meet
   at the flattest point between them.
5. What is left of the bends, KINK_DEG or more, are kinks, grown the same way. Bends the same way with less than
   MIN_STRAIGHT_M between them are one: the curve round the lake at Melbourne. Gaps between corners and kinks
   shorter than MIN_STRAIGHT_M are given to those on either side; the rest are straights.
6. Distances run from the outline's first point (the start of MultiViewer's lap), and a
   segment spanning that point is cut in two with the same label.

Distances are metres along this smoothed outline; its length (lap_length_m) is within
about 1% of the official one. After changing where segments start and end, see METHOD.
"""
import json
from dataclasses import dataclass
from string import ascii_uppercase

import numpy as np
import pyarrow as pa

SEGMENTS_ENDPOINT = "segments"
CENTERLINE_ENDPOINT = "centerline"
# Names the centerline, and is in every outline's layout_id (alignment.layout_id): bump it when that line moves, and
# all outlines are built again. Not bumped when only the boundaries changed (2027-01-01: kinks, and corners kept in
# their label's bend): track_crossings sees those itself (crossings.boundaries_id).
METHOD = "curvature-v1"

MIN_STEP_M = 1.0
STEP_M = 1.0
SMOOTH_M = 10.0
# Sparse outlines (Suzuka: a point every ~16 m) get smoothed over this many point spacings.
SMOOTH_SPACINGS = 0.8
APEX_SEARCH_M = 60.0
EXTENT_FRACTION = 0.3
MIN_CURVATURE = 1 / 1000  # 1/m
# Flatter than this is straight enough to end any corner, however tight its apex.
STRAIGHT_CURVATURE = 1 / 400  # 1/m
MIN_BEND_DEG = 3.0
KINK_DEG = 15.0
# A point this close to a bend nobody else has, turning SLIP_TIMES as much as the one it is in, was put too far
# along: Monaco's T11, past the right-hander of the harbour chicane.
SLIP_M = 30.0
SLIP_TIMES = 3.0
# A second or two: between two corners a car is still turning, or braking for the next.
MIN_STRAIGHT_M = 100.0

CORNER = "corner"
KINK = "kink"
STRAIGHT = "straight"

SEGMENTS_SCHEMA = pa.schema([
    ("meeting_key", pa.int32()),
    ("circuit_key", pa.int32()),
    ("layout_year", pa.int16()),
    ("method", pa.string()),
    # Order around the lap from the start, 1-based.
    ("segment", pa.int16()),
    ("kind", pa.string()),
    # "T9", "T1A"; a kink is named after the corner before it, "K9", or "K9A" and "K9B"; a straight after what
    # is either side, "T18-T1", "T9-K9".
    ("label", pa.string()),
    ("corner_number", pa.int16()),
    ("corner_letter", pa.string()),
    ("start_m", pa.float32()),
    ("end_m", pa.float32()),
    # Corners and kinks only: the curvature peak, its radius, and left or right.
    ("apex_m", pa.float32()),
    ("min_radius_m", pa.float32()),
    ("direction", pa.string()),
    # Heading change over the segment in degrees, left positive.
    ("turn_deg", pa.float32()),
    ("lap_length_m", pa.float32()),
])


@dataclass(frozen=True)
class Segment:
    kind: str
    label: str
    start_m: float
    end_m: float
    turn_deg: float
    corner_number: int | None = None
    corner_letter: str | None = None
    apex_m: float | None = None
    min_radius_m: float | None = None
    direction: str | None = None


CENTERLINE_SCHEMA = pa.schema([
    ("meeting_key", pa.int32()),
    ("circuit_key", pa.int32()),
    ("layout_year", pa.int16()),
    ("method", pa.string()),
    # Order around the lap from the start, 0-based.
    ("point", pa.int32()),
    # Distance from the start, on the same scale as the segments' start_m and end_m.
    ("s_m", pa.float64()),
    # Metres, in the layout's frame: OpenF1 location x, y are this frame in decimetres.
    ("x_m", pa.float64()),
    ("y_m", pa.float64()),
    # Direction of travel, radians anticlockwise from +x.
    ("heading_rad", pa.float64()),
    # Signed, 1/m; positive turns left.
    ("curvature", pa.float64()),
    ("lap_length_m", pa.float64()),
])


@dataclass(frozen=True)
class Centerline:
    """The smoothed closed outline, every STEP_M or so: x, y in metres, s the distance to each point."""
    x: np.ndarray
    y: np.ndarray
    s: np.ndarray
    # Direction of travel at each point, radians anticlockwise from +x.
    heading: np.ndarray
    # Signed curvature at each point, 1/m; positive turns left.
    curvature: np.ndarray
    length_m: float


def clean_outline(x: np.ndarray, y: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Outline points without jitter, and without a tail that runs past the start."""
    keep = [0]
    for i in range(1, len(x)):
        if np.hypot(x[i] - x[keep[-1]], y[i] - y[keep[-1]]) >= MIN_STEP_M:
            keep.append(i)
    x, y = x[keep], y[keep]
    while len(x) > 3:
        travel = (x[-1] - x[-2], y[-1] - y[-2])
        closing = (x[0] - x[-1], y[0] - y[-1])
        if travel[0] * closing[0] + travel[1] * closing[1] < 0 or np.hypot(*closing) < MIN_STEP_M:
            x, y = x[:-1], y[:-1]
        else:
            break
    if len(x) < 4:
        raise ValueError("outline has too few distinct points")
    return x, y


def centerline(layout: dict) -> Centerline:
    """The layout's outline cleaned, resampled, smoothed, with its curvature."""
    x, y = clean_outline(np.asarray(layout["x"], float) / 10, np.asarray(layout["y"], float) / 10)
    smooth_m = max(SMOOTH_M, SMOOTH_SPACINGS * float(np.median(np.hypot(np.diff(x), np.diff(y)))))
    xc, yc = np.r_[x, x[0]], np.r_[y, y[0]]
    s_raw = np.r_[0, np.cumsum(np.hypot(np.diff(xc), np.diff(yc)))]
    length = float(s_raw[-1])
    n = max(round(length / STEP_M), 8)
    ds = length / n
    s = np.arange(n) * ds
    # Circular Gaussian smoothing in the frequency domain: the loop has no ends to pad.
    gain = np.exp(-2 * (np.pi * np.fft.rfftfreq(n, d=ds) * smooth_m) ** 2)
    xs = np.fft.irfft(np.fft.rfft(np.interp(s, s_raw, xc)) * gain, n)
    ys = np.fft.irfft(np.fft.rfft(np.interp(s, s_raw, yc)) * gain, n)
    heading = np.arctan2(np.roll(ys, -1) - ys, np.roll(xs, -1) - xs)  # of the step i -> i+1
    dh = np.angle(np.exp(1j * (np.roll(heading, -1) - heading)))  # wrapped to (-pi, pi]
    curvature = (dh + np.roll(dh, 1)) / 2 / ds  # centred on point i
    tangent = np.arctan2(np.roll(ys, -1) - np.roll(ys, 1), np.roll(xs, -1) - np.roll(xs, 1))  # centred on point i
    return Centerline(xs, ys, s, tangent, curvature, length)


def _corner_points(layout: dict, line: Centerline) -> list[tuple[int, int | None, str | None]]:
    """(index on the centerline, number, letter) of each numbered corner, in lap order.

    The point nearest the corner's trackPosition, looked for only near its `length`
    (distance along the raw outline, decimetres): on a figure-eight a corner can sit
    near the other half of the track.
    """
    raw_x, raw_y = np.asarray(layout["x"], float), np.asarray(layout["y"], float)
    raw_length = float(np.sum(np.hypot(np.diff(raw_x), np.diff(raw_y)))) / 10
    n = len(line.s)
    ds = line.length_m / n
    found = []
    for c in layout.get("corners") or []:
        pos = c.get("trackPosition") or {}
        if "x" not in pos or "y" not in pos:
            continue
        dist = np.hypot(line.x - pos["x"] / 10, line.y - pos["y"] / 10)
        if c.get("length") is not None and raw_length > 0:
            guess = c["length"] / 10 * line.length_m / raw_length / ds
            window = np.arange(int(guess - 100 / ds), int(guess + 100 / ds) + 1) % n
            i = int(window[np.argmin(dist[window])])
        else:
            i = int(np.argmin(dist))
        found.append((i, c.get("number"), c.get("letter") or None))
    found.sort(key=lambda f: f[0])
    # Two corners on one point would make an empty corner; keep the first.
    return [f for j, f in enumerate(found) if j == 0 or f[0] != found[j - 1][0]]


def _bends(line: Centerline) -> list[tuple[int, int]]:
    """(start, end) of each stretch that curves one way and turns MIN_BEND_DEG, unrolled: end may be > n."""
    k, n = line.curvature, len(line.s)
    way = np.where(np.abs(k) >= MIN_CURVATURE, np.sign(k), 0)
    changes = np.flatnonzero(way != np.roll(way, 1))
    if not len(changes):
        return [(0, n)] if way[0] else []
    found = []
    for a, b in zip(changes, np.r_[changes[1:], changes[0] + n]):
        if way[a] and abs(np.degrees(np.sum(k[np.arange(a, b) % n]) * line.length_m / n)) >= MIN_BEND_DEG:
            found.append((int(a), int(b)))
    return found


def _apexes(line: Centerline, points: list[int]) -> tuple[list[int], list[bool]]:
    """Each corner's apex, and whether it is a curvature peak; an index on the unrolled loop."""
    n, m, a = len(line.s), len(points), np.abs(line.curvature)
    reach = int(APEX_SEARCH_M / (line.length_m / n))
    bends = [(b0 + t * n, b1 + t * n) for b0, b1 in _bends(line) for t in (-1, 0, 1)]

    def away(bend, p):
        return max(bend[0] - p, p - bend[1] + 1, 0)

    def turn(bend):
        return abs(np.sum(line.curvature[np.arange(*bend) % n]))

    nearest = [min(bends, key=lambda b: away(b, p), default=None) for p in points]
    taken = {b[0] % n for b in nearest if b}
    labelled = {b[0] % n for b, p in zip(nearest, points) if b and not away(b, p)}  # with a label in them
    apexes, has_peak = [], []
    for j, p in enumerate(points):
        prev = points[j - 1] - (n if j == 0 else 0)
        nxt = points[(j + 1) % m] + (n if j == m - 1 else 0)
        lo = max(p - reach, (prev + p) // 2 + 1) if m > 1 else p - reach
        hi = min(p + reach, (p + nxt) // 2) if m > 1 else p + reach
        near = [b for b in bends if b[0] <= hi and b[1] > lo]
        if near:
            bend = min(near, key=lambda b: away(b, p))
            if away(bend, p) and bend[0] % n in labelled:
                # Beside another corner's bend, and its own is too slight to be one: it is where its label is.
                own = [b for b in near if b[0] % n not in labelled]
                between = (max((b[1] for b in near if b[1] <= p), default=lo), min((b[0] for b in near if b[0] > p), default=hi + 1))
                bend = min(own, key=lambda b: away(b, p), default=between)
            free = [b for b in near if b[0] % n not in taken and away(b, p) * line.length_m / n <= SLIP_M
                    and turn(b) >= SLIP_TIMES * turn(bend)]
            if free:
                lo, hi = max(free, key=turn)
                taken.add(lo % n)
                hi -= 1
            else:
                lo, hi = max(lo, bend[0]), min(hi, bend[1] - 1)
        window = np.arange(lo, hi + 1)
        # A window edge can sit on the flank of a neighbour in the same bend, higher than this
        # corner's own peak, so edges aren't peaks.
        here, before, after = a[window % n], a[(window - 1) % n], a[(window + 1) % n]
        peaks = window[(here >= before) & (here > after)]
        has_peak.append(bool(len(peaks)))
        # No peak: the corner is part of a longer sweep, and its point is the best apex there is.
        apexes.append(int(peaks[np.argmax(a[peaks % n])]) if len(peaks) else min(max(p, lo), hi))
    return apexes, has_peak


def _grow(line: Centerline, apex: int, left: int, right: int) -> tuple[int, int]:
    """(start, end) of the bend round an apex, no further than left and right."""
    k, n = line.curvature, len(line.s)
    a, sign = np.abs(k), np.sign(k[apex % n])
    # MIN_CURVATURE keeps a corner out of the noise on the straights around it, but not
    # past half its own peak: a numbered kink that barely bends still gets some length.
    peak = a[apex % n]
    threshold = max(min(EXTENT_FRACTION * peak, STRAIGHT_CURVATURE), min(MIN_CURVATURE, 0.5 * peak))
    start = apex
    while start - 1 > left and np.sign(k[(start - 1) % n]) == sign and a[(start - 1) % n] >= threshold:
        start -= 1
    end = apex + 1
    while end <= right and np.sign(k[end % n]) == sign and a[end % n] >= threshold:
        end += 1
    return start, end


def _spans(line: Centerline, points: list[int]) -> tuple[list[tuple[int, int, int]], list[list[tuple[int, int, int]]]]:
    """(start, apex, end) per corner, and of the kinks after each, as indices on an unrolled loop: start may be < 0, end > n."""
    k, n, m = line.curvature, len(line.s), len(points)
    ds, a = line.length_m / n, np.abs(line.curvature)
    apexes, has_peak = _apexes(line, points)
    # The flattest point between consecutive apexes bounds both corners. Next to a
    # corner with no peak the flattest point is just beside it, so take the midpoint.
    limits = []
    for j in range(m):
        nj = (j + 1) % m
        p = apexes[j]
        q = apexes[nj] + (n if j == m - 1 else 0)
        between = np.arange(p + 1, q)
        if not len(between):
            limits.append(p)
        elif has_peak[j] and has_peak[nj]:
            limits.append(int(between[np.argmin(a[between % n])]))
        else:
            limits.append((p + q) // 2)
    spans = []
    for j, c in enumerate(apexes):
        left = limits[j - 1] - (n if j == 0 else 0) if m > 1 else c - n // 2
        right = limits[j] if m > 1 else c + n // 2
        start, end = _grow(line, c, left, right)
        spans.append([start, c, end])
    kinks = []
    for j in range(m):
        lo, hi = spans[j][2], spans[(j + 1) % m][0] + (n if j == m - 1 else 0)
        found, bend_end = [], lo
        for b0, b1 in sorted((b0 + t * n, b1 + t * n) for b0, b1 in _bends(line) for t in (-1, 0, 1)):
            b0, b1 = max(b0, lo), min(b1, hi)
            if b1 <= b0 or abs(np.degrees(np.sum(k[np.arange(b0, b1) % n]) * ds)) < MIN_BEND_DEG:
                continue
            c = b0 + int(np.argmax(a[np.arange(b0, b1) % n]))
            start, end = _grow(line, c, b0 - 1, b1 - 1)
            last = found[-1] if found else None
            if last and np.sign(k[last[1] % n]) == np.sign(k[c % n]) and (b0 - bend_end) * ds < MIN_STRAIGHT_M:
                found[-1] = [last[0], max(last[1], c, key=lambda i: a[i % n]), end]
            else:
                found.append([start, c, end])
            bend_end = b1
        kinks.append([f for f in found if abs(np.degrees(np.sum(k[np.arange(f[0], f[2]) % n]) * ds)) >= KINK_DEG])
    # A gap too short to be a straight goes to what is either side, cut at the flattest point.
    lap = [span for j in range(m) for span in (spans[j], *kinks[j])]
    for i, one in enumerate(lap):
        last = i == len(lap) - 1
        two, wrap = lap[0 if last else i + 1], n if last else 0
        end, start = one[2], two[0] + wrap
        if 0 < (start - end) * ds < MIN_STRAIGHT_M and (one is not two):
            gap = np.arange(end, start + 1)
            # It can cross zero more than once: then the crossing nearest its middle.
            zero = gap[1:][np.sign(k[gap[1:] % n]) != np.sign(k[gap[:-1] % n])]
            cut = int(min(zero, key=lambda g: abs(g - gap.mean())) if len(zero) else gap[np.argmin(a[gap % n])])
            one[2], two[0] = cut, cut - wrap
    return [tuple(s) for s in spans], [[tuple(s) for s in found] for found in kinks]


def _label(number: int | None, letter: str | None) -> str:
    return f"T{number}{letter or ''}" if number is not None else "T?"


def track_segments(layout: dict) -> list[Segment]:
    """Corners and straights covering the lap from 0 to its length, in order."""
    line = centerline(layout)
    n = len(line.s)
    ds = line.length_m / n
    k = line.curvature
    points = _corner_points(layout, line)
    if not points:
        turn = float(np.degrees(np.sum(k) * ds))
        return [Segment(STRAIGHT, "straight", 0.0, line.length_m, turn)]
    spans, kinks = _spans(line, [p for p, _, _ in points])

    def turn_deg(i0, i1):
        return float(np.degrees(np.sum(k[np.arange(i0, i1) % n]) * ds))

    bends = []  # (span, kind, label, number, letter), in lap order
    for span, after, (_, num, let) in zip(spans, kinks, points):
        bends.append((span, CORNER, _label(num, let), num, let))
        if len(after) > len(ascii_uppercase):
            raise ValueError(f"{len(after)} kinks after {_label(num, let)}")
        for i, kink in enumerate(after):
            bends.append((kink, KINK, "K" + _label(num, let)[1:] + (ascii_uppercase[i] if len(after) > 1 else ""), None, None))
    pieces = []  # (start index, end index, Segment without positions), unrolled
    for i, ((s, c, e), kind, label, num, let) in enumerate(bends):
        turn = turn_deg(s, e)
        pieces.append((s, e, {
            "kind": kind, "label": label, "turn_deg": turn, "corner_number": num, "corner_letter": let,
            "apex_m": (c % n) * ds, "min_radius_m": float(1 / max(abs(k[c % n]), 1e-9)),
            "direction": "left" if turn > 0 else "right",
        }))
        last = i == len(bends) - 1
        nxt = bends[0 if last else i + 1]
        nxt_start = nxt[0][0] + (n if last else 0)
        if nxt_start > e:
            pieces.append((e, nxt_start, {
                "kind": STRAIGHT, "label": f"{label}-{nxt[2]}", "turn_deg": turn_deg(e, nxt_start),
            }))
    # Lay the unrolled pieces onto [0, n): shift into range, cut any that span the start.
    segments = []
    for s, e, fields in pieces:
        shift = (s // n) * n
        s, e = s - shift, e - shift
        parts = [(s, e)] if e <= n else [(s, n), (0, e - n)]
        for p0, p1 in parts:
            part = dict(fields)
            if len(parts) > 1:
                part["turn_deg"] = turn_deg(p0, p1)
                if part.get("apex_m") is not None and not (p0 * ds <= part["apex_m"] < p1 * ds):
                    part.update(apex_m=None, min_radius_m=None)
            segments.append(Segment(start_m=p0 * ds, end_m=p1 * ds, **part))
    segments.sort(key=lambda g: g.start_m)
    return segments


def _layout(layout_row: dict) -> dict:
    payload = layout_row["payload"]
    return json.loads(payload) if isinstance(payload, str) else payload


def centerline_table(layout_row: dict) -> pa.Table:
    """The centerline of one track_layout row, one row per point: what segments' distances are measured along."""
    line = centerline(_layout(layout_row))
    n = len(line.s)
    return pa.table({
        "meeting_key": pa.array([layout_row["meeting_key"]] * n, pa.int32()),
        "circuit_key": pa.array([layout_row["circuit_key"]] * n, pa.int32()),
        "layout_year": pa.array([layout_row["layout_year"]] * n, pa.int16()),
        "method": pa.array([METHOD] * n, pa.string()),
        "point": pa.array(np.arange(n), pa.int32()),
        "s_m": line.s,
        "x_m": line.x,
        "y_m": line.y,
        "heading_rad": line.heading,
        "curvature": line.curvature,
        "lap_length_m": np.full(n, line.length_m),
    }, schema=CENTERLINE_SCHEMA)


def segments_table(layout_row: dict) -> pa.Table:
    """The segments of one track_layout row (meeting_key, circuit_key, layout_year, payload as a dict or JSON)."""
    segments = track_segments(_layout(layout_row))
    length = segments[-1].end_m
    rows = [{
        "meeting_key": layout_row["meeting_key"],
        "circuit_key": layout_row["circuit_key"],
        "layout_year": layout_row["layout_year"],
        "method": METHOD,
        "segment": i,
        "kind": g.kind,
        "label": g.label,
        "corner_number": g.corner_number,
        "corner_letter": g.corner_letter,
        "start_m": g.start_m,
        "end_m": g.end_m,
        "apex_m": g.apex_m,
        "min_radius_m": g.min_radius_m,
        "direction": g.direction,
        "turn_deg": g.turn_deg,
        "lap_length_m": length,
    } for i, g in enumerate(segments, 1)]
    return pa.Table.from_pylist(rows, schema=SEGMENTS_SCHEMA)
