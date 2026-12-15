"""Split a MultiViewer track layout into corners and straights, from its geometry alone.

Every metre of the lap falls in exactly one segment, so per-lap analysis can sum them:

    segments = track_segments(json.loads(row["payload"]))   # row: a track_layout record
    table = segments_table(row)

Airflow writes them to bronze_multiviewer.track_segments, a native BigQuery table
rebuilt from all layouts each run; it isn't a lake table. Alongside it goes the smoothed
centerline the distances are measured along (centerline_table), to
bronze_multiviewer.track_centerline, so telemetry can be placed on the same scale.

MultiViewer's numbered corners decide which corners there are and their names; the
outline's curvature decides where each starts and ends. Everything between two corners
is a straight, unnumbered kinks included. Whether a corner is taken flat is a speed
question for later models, not this one.

How (MultiViewer's outline is one real lap of position samples, in decimetres):
1. Clean: drop jitter (points under MIN_STEP_M apart) and trailing points that run past
   the start, so closing the loop doesn't double back.
2. Resample the closed loop every STEP_M and smooth it (Gaussian, SMOOTH_M or more for
   sparse outlines), then take the signed curvature from the heading.
3. Each numbered corner's apex is the highest curvature peak within APEX_SEARCH_M of its
   point, and nearer it than to the next corner's.
   Between neighbouring apexes, the flattest point is the furthest either may reach.
4. A corner grows from its apex while curvature keeps its sign and stays above
   EXTENT_FRACTION of the apex's (and MIN_CURVATURE, for all but faint kinks). Gaps shorter than MIN_STRAIGHT_M
   are given to the corners on either side; the rest are straights.
5. Distances run from the outline's first point (the start of MultiViewer's lap), and a
   segment spanning that point is cut in two with the same label.

Distances are metres along this smoothed outline; its length (lap_length_m) is within
about 1% of the official one. Change the constants or the method and bump METHOD:
manual corrections are tied to it.
"""
import json
from dataclasses import dataclass

import numpy as np
import pyarrow as pa

SEGMENTS_ENDPOINT = "track_segments"
CENTERLINE_ENDPOINT = "track_centerline"
# Names the algorithm and its constants; bump on any change that moves boundaries.
METHOD = "curvature-v1"

MIN_STEP_M = 1.0
STEP_M = 1.0
SMOOTH_M = 10.0
# Sparse outlines (Suzuka: a point every ~16 m) get smoothed over this many point spacings.
SMOOTH_SPACINGS = 0.8
APEX_SEARCH_M = 60.0
EXTENT_FRACTION = 0.3
MIN_CURVATURE = 1 / 1000  # 1/m
MIN_STRAIGHT_M = 10.0

CORNER = "corner"
STRAIGHT = "straight"

SEGMENTS_SCHEMA = pa.schema([
    ("meeting_key", pa.int32()),
    ("circuit_key", pa.int32()),
    ("layout_year", pa.int16()),
    ("method", pa.string()),
    # Order around the lap from the start, 1-based.
    ("segment", pa.int16()),
    ("kind", pa.string()),
    # "T9", "T1A"; a straight is named after its corners, "T18-T1".
    ("label", pa.string()),
    ("corner_number", pa.int16()),
    ("corner_letter", pa.string()),
    ("start_m", pa.float32()),
    ("end_m", pa.float32()),
    # Corners only: the curvature peak, its radius, and left or right.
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


def _corner_spans(line: Centerline, points: list[int]) -> list[tuple[int, int, int]]:
    """(start, apex, end) per corner, as indices on an unrolled loop: start may be < 0, end > n."""
    k, n, m = line.curvature, len(line.s), len(points)
    ds = line.length_m / n
    a = np.abs(k)
    reach = int(APEX_SEARCH_M / ds)
    apexes, has_peak = [], []
    for j, p in enumerate(points):
        prev = points[j - 1] - (n if j == 0 else 0)
        nxt = points[(j + 1) % m] + (n if j == m - 1 else 0)
        lo = max(p - reach, (prev + p) // 2 + 1) if m > 1 else p - reach
        hi = min(p + reach, (p + nxt) // 2) if m > 1 else p + reach
        window = np.arange(lo, hi + 1)
        # The highest peak of |curvature| in the window. A window edge can sit on a
        # neighbour's flank, higher than this corner's own peak, so edges aren't peaks.
        here, before, after = a[window % n], a[(window - 1) % n], a[(window + 1) % n]
        peaks = window[(here >= before) & (here > after)]
        # No peak: the corner is part of a longer sweep, and its point is the best apex there is.
        has_peak.append(bool(len(peaks)))
        apexes.append(int(peaks[np.argmax(a[peaks % n])]) if len(peaks) else p)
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
        sign = np.sign(k[c % n])
        # MIN_CURVATURE keeps a corner out of the noise on the straights around it, but not
        # past half its own peak: a numbered kink that barely bends still gets some length.
        threshold = max(EXTENT_FRACTION * a[c % n], min(MIN_CURVATURE, 0.5 * a[c % n]))
        left = limits[j - 1] - (n if j == 0 else 0) if m > 1 else c - n // 2
        right = limits[j] if m > 1 else c + n // 2

        start = c
        while start - 1 > left and np.sign(k[(start - 1) % n]) == sign and a[(start - 1) % n] >= threshold:
            start -= 1
        end = c + 1
        while end <= right and np.sign(k[end % n]) == sign and a[end % n] >= threshold:
            end += 1
        spans.append([start, c, end])
    # A gap too short to be a straight goes to the corners either side, cut at the limit.
    for j in range(m if m > 1 else 0):
        nj = (j + 1) % m
        wrap = n if nj == 0 else 0
        end, next_start = spans[j][2], spans[nj][0] + wrap
        if (next_start - end) * ds < MIN_STRAIGHT_M:
            cut = min(max(limits[j] + 1, end), next_start)
            spans[j][2] = cut
            spans[nj][0] = cut - wrap
    return [tuple(s) for s in spans]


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
    spans = _corner_spans(line, [p for p, _, _ in points])
    labels = [_label(num, let) for _, num, let in points]

    def turn_deg(i0, i1):
        return float(np.degrees(np.sum(k[np.arange(i0, i1) % n]) * ds))

    pieces = []  # (start index, end index, Segment without positions), unrolled
    m = len(spans)
    for j, ((s, c, e), (_, num, let)) in enumerate(zip(spans, points)):
        turn = turn_deg(s, e)
        pieces.append((s, e, {
            "kind": CORNER, "label": labels[j], "turn_deg": turn, "corner_number": num, "corner_letter": let,
            "apex_m": (c % n) * ds, "min_radius_m": float(1 / max(abs(k[c % n]), 1e-9)),
            "direction": "left" if turn > 0 else "right",
        }))
        nxt_start = spans[(j + 1) % m][0] + (n if j == m - 1 else 0)
        if nxt_start > e:
            pieces.append((e, nxt_start, {
                "kind": STRAIGHT, "label": f"{labels[j]}-{labels[(j + 1) % m]}", "turn_deg": turn_deg(e, nxt_start),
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
