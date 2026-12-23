"""A centerline built from a race's own positions, with MultiViewer's segments moved onto it.

OpenF1 positions are snapped to a path of their own. Where MultiViewer's outline differs
from that path by more than a shift and a rotation (track_alignment can't fix it: Shanghai,
Miami, Yas Marina, 2026-12-20), positions in those stretches fall off the line and their
boundaries go untimed. So the feed's own path becomes the centerline:

    outline, gaps = build_outline(location, centerline, segments, alignment, session_key=9673)
    name = lake_name(multiviewer.SOURCE, OUTLINE_ENDPOINT, 2024, meeting_key=1233)
    line, segs = outline_tables(outline, centerline, segments)   # for any meeting of that layout

How:
1. Every driver's moving positions (MIN_MPS or faster, no held repeats), placed on the
   meeting's MultiViewer centerline (track_position.match_to_centerline, after `alignment`).
2. Their median x and y per BIN_M of MultiViewer distance, smoothed (SMOOTH_M) and resampled
   every STEP_M: a path in the feed's own frame, with its own distances from MultiViewer's start.
3. Each point keeps the MultiViewer distance it came from (layout_s_m), so segment boundaries,
   apexes and corner labels carry over by distance: nothing is renumbered.

Positions are ordered by MultiViewer's outline, so it has to be roughly right (within
MATCH_OFF_M); a stretch with too few positions (MAX_THIN_RUN_M) fails the build rather than
cut a corner. METHOD names this algorithm in track_centerline and track_segments, beside
track_segments.METHOD. Meetings without an outline get MultiViewer's geometry under METHOD
(fallback_tables), so every meeting has one.
"""
import numpy as np
import pyarrow as pa
import pyarrow.compute as pc

from f1data.multiviewer.track_alignment import layout_id
from f1data.multiviewer.track_position import (
    alignment_gaps,
    apply_alignment,
    match_to_centerline,
    racing_samples,
)
from f1data.multiviewer.track_segments import CENTERLINE_SCHEMA, SEGMENTS_SCHEMA

OUTLINE_ENDPOINT = "track_outline"
# Names the algorithm and its constants; bump on any change that moves the outline.
METHOD = "telemetry-v1"

# A position counts when the car moves at least this fast both sides of it: slow corners in,
# a held position (repeated, then a jump) and the garage out. Pit-lane passes are outvoted by the median.
MIN_MPS = 10.0
MAX_MPS = 100.0
MAX_STEP_S = 1.0
# Further than this from MultiViewer's line, a position isn't placed on it reliably.
MATCH_OFF_M = 25.0
# Positions are binned by MultiViewer distance this finely; a bin with fewer is filled from its neighbours.
BIN_M = 1.0
MIN_BIN_SAMPLES = 5
# Filled bins in a row longer than this would cut a corner: no outline.
MAX_THIN_RUN_M = 20.0
# Gaussian smoothing along the lap (sigma), and the spacing of the resampled points.
SMOOTH_M = 3.0
STEP_M = 1.0

OUTLINE_SCHEMA = pa.schema([
    # The layout the outline was built against (track_alignment.layout_id of its MultiViewer centerline).
    ("circuit_key", pa.int32()),
    ("layout_year", pa.int16()),
    ("layout_id", pa.string()),
    ("method", pa.string()),
    # The session whose positions built it.
    ("session_key", pa.int32()),
    ("point", pa.int32()),
    # Distance from the start, metres along this outline; and along MultiViewer's at the same place
    # (its lap: layout_lap_length_m).
    ("s_m", pa.float64()),
    ("layout_s_m", pa.float64()),
    # Metres, in OpenF1's frame (location x, y / 10).
    ("x_m", pa.float64()),
    ("y_m", pa.float64()),
    ("heading_rad", pa.float64()),
    ("curvature", pa.float64()),
    ("lap_length_m", pa.float64()),
    ("layout_lap_length_m", pa.float64()),
])


def moving_samples(t, x, y):
    """Which of one car's samples (time order, metres) are moving: steps both sides MIN_MPS to MAX_MPS, at most MAX_STEP_S."""
    t, x, y = (np.asarray(a, float) for a in (t, x, y))
    if len(t) < 3:
        return np.zeros(len(t), bool)
    valid = np.isfinite(x) & np.isfinite(y) & ~((x == 0) & (y == 0))
    dt = np.diff(t)
    with np.errstate(divide="ignore", invalid="ignore"):
        v = np.hypot(np.diff(x), np.diff(y)) / dt
    ok = (dt > 0) & (dt <= MAX_STEP_S) & (v >= MIN_MPS) & (v <= MAX_MPS) & valid[1:] & valid[:-1]
    return np.r_[False, ok] & np.r_[ok, False]


def _driver_positions(location: pa.Table):
    """Per driver: (t seconds, x, y metres), time-ordered, one sample per time; no position is x = y = 0."""
    loc = location.filter(pc.and_(pc.is_valid(location["date"]), pc.is_valid(location["driver_number"])))
    loc = loc.sort_by([("driver_number", "ascending"), ("date", "ascending")])
    driver = loc["driver_number"].to_numpy(zero_copy_only=False)
    t = pc.cast(loc["date"], pa.timestamp("us", tz="UTC")).cast(pa.int64()).to_numpy(zero_copy_only=False) / 1e6
    missing = pc.or_(pc.is_null(loc["x"]), pc.is_null(loc["y"])).to_numpy(zero_copy_only=False)
    x = np.where(missing, 0.0, pc.fill_null(loc["x"], 0).to_numpy(zero_copy_only=False) / 10)
    y = np.where(missing, 0.0, pc.fill_null(loc["y"], 0).to_numpy(zero_copy_only=False) / 10)
    for d in np.unique(driver):
        one = driver == d
        td, first = np.unique(t[one], return_index=True)
        yield td - td[0], x[one][first], y[one][first]


def _smooth(v, spacing):
    """Circular Gaussian smoothing (SMOOTH_M) of evenly spaced values round a loop."""
    gain = np.exp(-2 * (np.pi * np.fft.rfftfreq(len(v), d=spacing) * SMOOTH_M) ** 2)
    return np.fft.irfft(np.fft.rfft(v) * gain, len(v))


def _longest_run(mask):
    """Longest run of True round a loop, in elements."""
    if mask.all():
        return len(mask)
    m = np.roll(mask, -int(np.argmin(mask)))  # start on a False, so no run wraps
    edges = np.diff(np.r_[0, m.astype(int), 0])
    return int(np.max(np.flatnonzero(edges == -1) - np.flatnonzero(edges == 1), initial=0))


def build_outline(
        location: pa.Table,
        centerline: pa.Table,
        segments: pa.Table,
        alignment: tuple[float, float, float],
        *,
        session_key: int,
    ) -> tuple[pa.Table, tuple[float, float, float]]:
    """The outline of one session's positions (OUTLINE_SCHEMA), and how far its racing positions sit from it.

    location: date, driver_number, x, y (OpenF1, decimetres), every driver: a race.
    centerline, segments: the meeting's MultiViewer rows (track_segments.METHOD). alignment: what
    puts these positions in the centerline's frame (track_alignment.session_alignment).
    The gaps are track_position.alignment_gaps of the session's racing positions: (median, worst
    stretch, share on track). Raises ValueError where positions are too few to follow the track.
    """
    line = centerline.sort_by("point")
    cx, cy, cs, ch = (line[c].to_numpy() for c in ("x_m", "y_m", "s_m", "heading_rad"))
    layout_length = float(line["lap_length_m"][0].as_py())
    S, X, Y, RX, RY = [], [], [], [], []
    for t, x, y in _driver_positions(location):
        missing = (x == 0) & (y == 0)
        ax, ay = apply_alignment(x, y, alignment)
        ax, ay = np.where(missing, 0.0, ax), np.where(missing, 0.0, ay)
        s, offset = match_to_centerline(t, ax, ay, cx, cy, cs, ch, layout_length)
        ok = moving_samples(t, x, y) & np.isfinite(s) & (np.abs(offset) <= MATCH_OFF_M)
        S.append(s[ok]), X.append(x[ok]), Y.append(y[ok])
        racing = racing_samples(t, x, y)
        RX.append(x[racing]), RY.append(y[racing])
    if not S:
        raise ValueError(f"session {session_key}: no positions")
    S, X, Y = np.concatenate(S), np.concatenate(X), np.concatenate(Y)

    # Median position per bin of MultiViewer distance; thin bins filled round the loop.
    n_bins = max(8, round(layout_length / BIN_M))
    bins = np.minimum((S / layout_length * n_bins).astype(int), n_bins - 1)
    counts = np.bincount(bins, minlength=n_bins)
    thick = np.flatnonzero(counts >= MIN_BIN_SAMPLES)
    run_m = _longest_run(counts < MIN_BIN_SAMPLES) * layout_length / n_bins
    if run_m > MAX_THIN_RUN_M:
        raise ValueError(f"session {session_key}: {run_m:.0f} m of the lap with too few positions")
    order = np.argsort(bins, kind="stable")
    starts = np.r_[0, np.cumsum(counts)]
    mx = np.array([np.median(X[order[starts[b]:starts[b + 1]]]) for b in thick])
    my = np.array([np.median(Y[order[starts[b]:starts[b + 1]]]) for b in thick])
    loop = np.r_[thick - n_bins, thick, thick + n_bins]
    every = np.arange(n_bins)
    bx = _smooth(np.interp(every, loop, np.tile(mx, 3)), layout_length / n_bins)
    by = _smooth(np.interp(every, loop, np.tile(my, 3)), layout_length / n_bins)
    centres = (every + 0.5) * layout_length / n_bins

    # Distance along the new path at each bin centre, from where MultiViewer's distance is 0.
    steps = np.hypot(np.diff(np.r_[bx, bx[0]]), np.diff(np.r_[by, by[0]]))
    length = float(steps.sum())
    along = np.r_[0, np.cumsum(steps)[:-1]]
    along -= np.interp(0.0, [centres[-1] - layout_length, centres[0]], [along[-1] - length, along[0]])

    # Resample evenly from its start; each point keeps the MultiViewer distance it came from.
    n = max(8, round(length / STEP_M))
    s_new = np.arange(n) * length / n
    ext_along = np.r_[along[-1] - length, along, along[0] + length]
    xs = np.interp(s_new, ext_along, np.r_[bx[-1], bx, bx[0]])
    ys = np.interp(s_new, ext_along, np.r_[by[-1], by, by[0]])
    layout_s = np.interp(s_new, ext_along, np.r_[centres[-1] - layout_length, centres, centres[0] + layout_length])
    layout_s %= layout_length

    ds = length / n
    heading = np.arctan2(np.roll(ys, -1) - ys, np.roll(xs, -1) - xs)
    dh = np.angle(np.exp(1j * (np.roll(heading, -1) - heading)))
    curvature = (dh + np.roll(dh, 1)) / 2 / ds
    tangent = np.arctan2(np.roll(ys, -1) - np.roll(ys, 1), np.roll(xs, -1) - np.roll(xs, 1))

    outline = pa.table({
        "circuit_key": pa.array([pc.unique(segments["circuit_key"])[0].as_py()] * n, pa.int32()),
        "layout_year": pa.array([pc.unique(segments["layout_year"])[0].as_py()] * n, pa.int16()),
        "layout_id": pa.array([layout_id(line)] * n, pa.string()),
        "method": pa.array([METHOD] * n, pa.string()),
        "session_key": pa.array([session_key] * n, pa.int32()),
        "point": pa.array(np.arange(n), pa.int32()),
        "s_m": s_new,
        "layout_s_m": layout_s,
        "x_m": xs,
        "y_m": ys,
        "heading_rad": tangent,
        "curvature": curvature,
        "lap_length_m": np.full(n, length),
        "layout_lap_length_m": np.full(n, layout_length),
    }, schema=OUTLINE_SCHEMA)
    gaps = alignment_gaps(np.concatenate(RX), np.concatenate(RY), xs, ys, s_new, tangent)
    return outline, gaps


def to_outline_distance(layout_m, outline: pa.Table) -> np.ndarray:
    """MultiViewer distances (metres along the layout's centerline, 0 to its lap length) as distances along the outline.

    0 stays 0 and the layout's lap length becomes the outline's, so segments still tile the lap.
    """
    line = outline.sort_by("point")
    s, layout_s = line["s_m"].to_numpy(), line["layout_s_m"].to_numpy()
    length = float(line["lap_length_m"][0].as_py())
    layout_length = float(line["layout_lap_length_m"][0].as_py())
    # Rising round the lap from about 0 at the outline's start (it can begin just under the layout's length).
    up = np.unwrap(layout_s, period=layout_length)
    up -= layout_length * np.round(up[0] / layout_length)
    layout_m = np.asarray(layout_m, float)
    out = np.interp(layout_m, np.r_[up - layout_length, up, up + layout_length], np.r_[s - length, s, s + length])
    out = np.clip(out, 0.0, length)
    out[layout_m <= 0] = 0.0
    out[layout_m >= layout_length] = length
    return out


def outline_tables(outline: pa.Table, centerline: pa.Table, segments: pa.Table) -> tuple[pa.Table, pa.Table]:
    """One meeting's centerline and segments (track_segments' schemas) under METHOD, from an outline of its layout.

    centerline, segments: the meeting's MultiViewer rows. Segments keep their numbers, labels and
    corners; their distances move onto the outline.
    """
    line = outline.sort_by("point")
    n = line.num_rows
    meeting = centerline["meeting_key"][0].as_py()
    centre = pa.table({
        "meeting_key": pa.array([meeting] * n, pa.int32()),
        "circuit_key": pa.array([segments["circuit_key"][0].as_py()] * n, pa.int32()),
        "layout_year": pa.array([segments["layout_year"][0].as_py()] * n, pa.int16()),
        "method": pa.array([METHOD] * n, pa.string()),
        "point": line["point"],
        "s_m": line["s_m"],
        "x_m": line["x_m"],
        "y_m": line["y_m"],
        "heading_rad": line["heading_rad"],
        "curvature": line["curvature"],
        "lap_length_m": line["lap_length_m"],
    }, schema=CENTERLINE_SCHEMA)
    segs = segments.sort_by("segment")
    moved = {
        "start_m": to_outline_distance(segs["start_m"].to_numpy(zero_copy_only=False).astype(float), line),
        "end_m": to_outline_distance(segs["end_m"].to_numpy(zero_copy_only=False).astype(float), line),
    }
    # A segment that reaches MultiViewer's lap end reaches the outline's, exactly: segment_times
    # closes the last segment at the next lap only when end_m >= lap_length_m. Both compared
    # in the segments' own precision (float32), not against the outline's float64 lap.
    reaches_end = (segs["end_m"].to_numpy(zero_copy_only=False) >= segs["lap_length_m"].to_numpy(zero_copy_only=False))
    moved["end_m"] = np.where(reaches_end, float(line["lap_length_m"][0].as_py()), moved["end_m"])
    apex = segs["apex_m"].to_numpy(zero_copy_only=False).astype(float)  # null -> NaN
    moved["apex_m"] = np.where(np.isnan(apex), np.nan, to_outline_distance(np.nan_to_num(apex), line))
    for col, values in moved.items():
        segs = segs.set_column(segs.schema.get_field_index(col), col,
                               pa.array(values, pa.float32(), mask=np.isnan(values)))
    segs = segs.set_column(segs.schema.get_field_index("lap_length_m"), "lap_length_m",
                           pa.array(np.full(segs.num_rows, line["lap_length_m"][0].as_py()), pa.float32()))
    segs = segs.set_column(segs.schema.get_field_index("method"), "method", pa.array([METHOD] * segs.num_rows))
    return centre, segs.cast(SEGMENTS_SCHEMA)


def fallback_tables(centerline: pa.Table, segments: pa.Table) -> tuple[pa.Table, pa.Table]:
    """A meeting's MultiViewer centerline and segments as they are, under METHOD: for a layout with no outline yet."""
    def relabel(table, schema):
        return table.set_column(table.schema.get_field_index("method"), "method",
                                pa.array([METHOD] * table.num_rows)).cast(schema)
    return relabel(centerline, CENTERLINE_SCHEMA), relabel(segments, SEGMENTS_SCHEMA)


def choose_outline(outlines: list[dict], circuit_key: int, layout: str, year: int | None) -> dict | None:
    """Which outline a meeting uses: of its circuit and layout_id, from its own season, else the nearest (earlier on a tie).

    outlines: one dict per outline with circuit_key, layout_id, year and session_key; for several
    in one season, the earliest session. year None (unknown): the latest. None if there's none.
    """
    mine = [o for o in outlines if o["circuit_key"] == circuit_key and o["layout_id"] == layout]
    if not mine:
        return None
    if year is None:
        return max(mine, key=lambda o: (o["year"], -o["session_key"]))
    return min(mine, key=lambda o: (abs(o["year"] - year), o["year"] > year, o["session_key"]))


def build_sessions(races: list[dict]) -> list[dict]:
    """The race each outline is built from: the first, by date_start, per circuit_key, layout_id and year.

    races: dicts with session_key, meeting_key, year, circuit_key, layout_id, date_start (any order).
    Each returned race also carries later_session_keys: the same season's later races on that
    layout, in date order, to build from when the first can't be.
    """
    groups = {}
    for r in sorted(races, key=lambda r: (r["date_start"], r["session_key"])):
        groups.setdefault((r["circuit_key"], r["layout_id"], r["year"]), []).append(r)
    builds = [{**g[0], "later_session_keys": [r["session_key"] for r in g[1:]]} for g in groups.values()]
    return sorted(builds, key=lambda r: r["session_key"])
