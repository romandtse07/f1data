"""The pit lane of a race as a line of its own, from where cars leave the track's line to where they rejoin it.

OpenF1 snaps a car in the pits to a path beside the track's, the same for every car. An outline
(f1data.track.outline) is one closed loop, with no room for it:

    lane = build_pit_lane(location, outline, visits, session_key=9998)

How:
1. Each visit's positions between leaving the outline and being back on it (ON_LINE_M). Visits give the
   time only, so a rough one will do (PAD_S).
2. One ordinary visit, near the median length and the straightest of those, is the first line. Every position is placed on it, and the
   median per bin, smoothed, is the next line: first until it reaches as far as the visits do, then finer each time (PASSES_M).
3. The line ends where fewer than MIN_END_SHARE of the visits have been.

The feed jumps a car from the track's path to the pit lane's, metres sideways (about 15 at Austin) and not at the
same place for each: so the lane's ends needn't touch the outline, and a map has to join them.

Distances (s_m) run along the lane from its start. track_s_m is the nearest point of the outline: it can
jump where the lane cuts across a bend, so don't order by it.

Which session draws a lane (lane_sessions) and when a stored one is out of date (lane_is_current) are here too.
"""
from datetime import datetime, timedelta

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc

PIT_LANE_ENDPOINT = "pit_lane"
# Names the algorithm and its constants; bump on any change that moves the line.
METHOD = "pit-visits-v1"

# On the track's line: the feed's scatter is centimetres.
ON_LINE_M = 0.5
# Back on it when this many positions in a row are: some lanes cross it on the way out.
ON_LINE_SAMPLES = 4
# At either end of a visit, positions this close, two in a row, are still the track's: the feed can carry a car on
# along the track, then jump it back to the pit lane's path, and a line through both would double back.
NEAR_LINE_M = 1.0
# A visit goes at least this far from it. Narrower than any pit lane.
MIN_OFF_M = 4.0
# Positions are looked for this long either side of the visit's times.
PAD_S = 25.0
# Without a time in, the visit is taken to be this long.
DEFAULT_LANE_S = 40.0
# For a stop OpenF1 has no pit record of: a car is out of the lane about this long after its out-lap starts at the
# line (the median; Monaco's, at the lane's end, 1 s). Rough, as PAD_S allows.
OUT_LAP_EXIT_S = 20.0
# Steps longer than this in time leave a visit out: its path can't be followed.
MAX_STEP_S = 3.0
# A position this close to the one before is the car standing, or a repeat.
MIN_MOVE_M = 0.3
# Shorter is no lane: a car the feed leaves standing at one point while it's in the pits.
MIN_LANE_M = 100.0
MIN_VISITS = 5
# Each pass: bin length, smoothing (sigma), and how far from the line a position can be and still be on the lane
# (not still on the track, or a stray). Wide at first: one visit's positions cut its bends.
PASSES_M = ((5.0, 5.0, 12.0), (2.0, 3.0, 5.0), (2.0, 3.0, 3.0))
MIN_BIN_SAMPLES = 2
# Each pass runs the line on this far at both ends, for visits that went further than the one before showed.
RUN_ON_M = 20
# The first pass is made this many times, as the visit it starts from can have left the track's line late. Not until
# the line stops growing: it can stand still for a few passes first.
GROWING_PASSES = 20
MIN_END_SHARE = 0.25
# Filled bins in a row longer than this would cut a corner: no lane.
MAX_THIN_RUN_M = 40.0
STEP_M = 1.0

PIT_LANE_SCHEMA = pa.schema([
    # The layout and session of the outline it leaves and rejoins, as in OUTLINE_SCHEMA.
    ("circuit_key", pa.int32()),
    ("layout_year", pa.int16()),
    ("layout_id", pa.string()),
    ("method", pa.string()),
    # The session whose visits drew it.
    ("session_key", pa.int32()),
    ("visits", pa.int32()),
    ("point", pa.int32()),
    # Along the lane from its entry, metres.
    ("s_m", pa.float64()),
    ("x_m", pa.float64()),
    ("y_m", pa.float64()),
    # The nearest point of the outline, as a distance along it, and how far that is (left of travel positive).
    ("track_s_m", pa.float64()),
    ("offset_m", pa.float64()),
    ("lane_length_m", pa.float64()),
    # The outline's points nearest its two ends, as distances along the outline.
    ("entry_m", pa.float64()),
    ("exit_m", pa.float64()),
])

_RACE = "Race"


def pit_visits(stops: list[dict]) -> list[dict]:
    """Visits for build_pit_lane, from one session's OpenF1 pit records.

    A stop's date is when the car leaves the lane. Without a lane_duration, lane_in is None.
    """
    visits = []
    for stop in stops:
        out, lane_s = datetime.fromisoformat(stop["date"]), stop.get("lane_duration")
        visits.append({"driver_number": stop["driver_number"], "lane_out": out,
                       "lane_in": None if lane_s is None else out - timedelta(seconds=lane_s)})
    return visits


def out_lap_visits(laps: list[dict]) -> list[dict]:
    """Visits for build_pit_lane, from a race's or sprint's OpenF1 lap records: one per out-lap, lane_in None.

    For races without pit records (OpenF1 has none before Spain 2023). Not for other sessions: a car
    is in the garage too long before its out-lap for its way in to be found.
    """
    return [{"driver_number": lap["driver_number"], "lane_in": None,
             "lane_out": datetime.fromisoformat(lap["date_start"]) + timedelta(seconds=OUT_LAP_EXIT_S)}
            for lap in laps if lap.get("is_pit_out_lap") and lap["lap_number"] > 1 and lap.get("date_start")]


def lane_sessions(outline: dict, sessions: list[dict]) -> list[int]:
    """The sessions an outline's pit lane may be drawn from, in order; none when no session has enough pit visits.

    The outline's own, its weekend's race, the weekend's others (latest first), then the season's other
    meetings on the layout: races in date order, then the rest. Never another season's.

    outline: session_key, meeting_key, year, layout_id. sessions (any order, each with positions): the same,
    plus session_name, date_start and visits, how many it has of them. Fewer than MIN_VISITS can't draw one.
    """
    def own_weekend(s):
        return s["meeting_key"] == outline["meeting_key"]

    usable = sorted((s for s in sessions if s["visits"] >= MIN_VISITS and s["year"] == outline["year"]
                     and (own_weekend(s) or s["layout_id"] == outline["layout_id"])),
                    key=lambda s: (s["date_start"], s["session_key"]))
    weekend, elsewhere = [s for s in usable if own_weekend(s)], [s for s in usable if not own_weekend(s)]
    # The outline's own can be another weekend's: its race gave none.
    ordered = ([s for s in usable if s["session_key"] == outline["session_key"]]
               + [s for s in weekend if s["session_name"] == _RACE] + weekend[::-1]
               + [s for s in elsewhere if s["session_name"] == _RACE] + elsewhere)
    return list(dict.fromkeys(s["session_key"] for s in ordered))


def lane_metadata(outline_points: str, tried: list[int], *, drawn: bool = True) -> dict[str, str]:
    """What a stored lane was drawn with, kept on its file; for an outline without one, a file with no rows.

    outline_points: alignment.layout_id of the outline itself, a fingerprint of its points. The outline's
    own layout_id is its MultiViewer layout's, and stays the same when it is rebuilt.
    tried: the sessions gone through, in order; the last drew it, unless none did (drawn False, no session_key).
    """
    return {"method": METHOD, "outline_points": outline_points, "session_key": str(tried[-1]) if drawn else "",
            "tried_session_keys": ",".join(map(str, tried))}


def lane_is_current(metadata: dict[str, str] | None, outline_points: str, sessions: list[int]) -> bool:
    """Whether a stored lane is what would be drawn now: same METHOD and outline, and no session to try before its own
    (sessions: lane_sessions) that wasn't tried then. Stored without a lane, no session at all that wasn't tried."""
    if not metadata:
        return False
    if not metadata.get("session_key"):
        return metadata == lane_metadata(outline_points, sessions, drawn=False)
    tried = metadata.get("tried_session_keys", "").count(",") + 1
    return bool(sessions) and metadata == lane_metadata(outline_points, sessions[:tried])


def nearest(px, py, ox, oy):
    """Index of the nearest line point to each position."""
    out = np.empty(len(px), int)
    for a in range(0, len(px), 1024):
        out[a:a + 1024] = ((px[a:a + 1024, None] - ox) ** 2 + (py[a:a + 1024, None] - oy) ** 2).argmin(axis=1)
    return out


def _seconds(values):
    return pc.cast(values, pa.timestamp("us", tz="UTC")).cast(pa.int64()).to_numpy(zero_copy_only=False) / 1e6


def _off_line(dx, dy, heading):
    """How far positions are from the line, given where they are from its nearest point. Between two points is on it."""
    along = np.abs(dx * np.cos(heading) + dy * np.sin(heading))
    across = dy * np.cos(heading) - dx * np.sin(heading)
    return np.hypot(across, np.maximum(along - STEP_M / 2, 0))


def visit_paths(location: pa.Table, outline: pa.Table, visits: list[dict]) -> list[np.ndarray]:
    """Each visit's positions between leaving the track's line and being back on it: rows of (x, y), metres, in time order, standing left out.

    visits: driver_number, lane_in (or None) and lane_out, datetimes. One whose positions
    don't go off the line and come back, or have a gap in time, is left out.
    """
    line = outline.sort_by("point")
    ox, oy, heading = (line[c].to_numpy() for c in ("x_m", "y_m", "heading_rad"))
    paths = []
    drivers = location["driver_number"].to_numpy(zero_copy_only=False)
    for driver in sorted({v["driver_number"] for v in visits}):
        one = location.filter(pa.array(drivers == driver))
        t = _seconds(one["date"])
        x, y = (pc.fill_null(one[c], 0).to_numpy(zero_copy_only=False) / 10 for c in ("x", "y"))
        placed = np.flatnonzero(~((x == 0) & (y == 0)))
        _, first = np.unique(t[placed], return_index=True)
        t, x, y = (v[placed[first]] for v in (t, x, y))
        for v in visits:
            if v["driver_number"] != driver:
                continue
            end = v["lane_out"].timestamp()
            begin = v["lane_in"].timestamp() if v["lane_in"] else end - DEFAULT_LANE_S
            w = np.flatnonzero((t >= begin - PAD_S) & (t <= end + PAD_S))
            inside = np.flatnonzero((t[w] >= begin) & (t[w] <= end))
            if not len(inside):
                continue
            i = nearest(x[w], y[w], ox, oy)
            off = _off_line(x[w] - ox[i], y[w] - oy[i], heading[i])
            far = inside[off[inside].argmax()]
            run = np.convolve(off < ON_LINE_M, np.ones(ON_LINE_SAMPLES), mode="valid") == ON_LINE_SAMPLES
            before = np.flatnonzero(run[:max(far - ON_LINE_SAMPLES + 1, 0)]) + ON_LINE_SAMPLES
            after = np.flatnonzero(run[far:]) + far
            if off[far] < MIN_OFF_M or not len(before) or not len(after):
                continue
            near = off < NEAR_LINE_M
            pair = np.flatnonzero(near[1:] & near[:-1])
            start = max(before[-1], np.max(pair[pair < far] + 2, initial=0))
            stop = min(after[0], np.min(pair[pair >= far], initial=len(w)))
            while start < far and near[start]:
                start += 1
            w = w[start:stop]
            if len(w) < 2:
                continue
            if np.diff(t[w]).max() <= MAX_STEP_S:
                moved = np.r_[True, np.hypot(np.diff(x[w]), np.diff(y[w])) >= MIN_MOVE_M]
                paths.append(np.c_[x[w], y[w]][moved])
    return paths


def _turning(path):
    """How much a path turns in all, radians: a car that rolls back, or jumps, turns the most."""
    step = np.diff(path @ [1, 1j])
    step = step[step != 0]
    return np.abs(np.angle(step[1:] * step[:-1].conj())).sum()


def _length(path):
    return np.hypot(*np.diff(path, axis=0).T).sum()


def _forward(x, y):
    """The points without those that go back on the ones before, where a car rolled back in its box."""
    z = x + 1j * y
    keep = [0]
    for j in range(1, len(z)):
        step = z[j] - z[keep[-1]]
        if step != 0 and (len(keep) < 2 or (step * (z[keep[-1]] - z[keep[-2]]).conjugate()).real > 0):
            keep.append(j)
    return x[keep], y[keep]


def _smooth(x, y, smooth_m):
    """The line evenly spaced (STEP_M) and smoothed, only ever going forward: (x, y)."""
    x, y = _forward(x, y)
    s = np.r_[0, np.cumsum(np.hypot(np.diff(x), np.diff(y)))]
    even = np.arange(0, s[-1], STEP_M)
    reach = int(4 * smooth_m / STEP_M)
    kernel = np.exp(-0.5 * (np.arange(-reach, reach + 1) * STEP_M / smooth_m) ** 2)
    kernel /= kernel.sum()
    return tuple(np.convolve(np.pad(np.interp(even, s, v), reach, mode="reflect", reflect_type="odd"), kernel, mode="valid")
                 for v in (x, y))


def _run_on(v):
    """Coordinates of a line with RUN_ON_M more at both ends, straight on."""
    k = np.arange(1, RUN_ON_M + 1) * STEP_M
    return np.r_[(v[0] + (v[0] - v[5]) / 5 * k)[::-1], v, v[-1] + (v[-1] - v[-6]) / 5 * k]


def _refine(fx, fy, paths, bin_m, smooth_m, off_m):
    """The next line: the median of the positions near this one per bin, as far as enough visits went."""
    fx, fy = _run_on(fx), _run_on(fy)
    visit = np.repeat(np.arange(len(paths)), [len(p) for p in paths])
    x, y = np.concatenate(paths).T
    k = nearest(x, y, fx, fy)
    on = np.hypot(x - fx[k], y - fy[k]) <= off_m
    x, y, k, visit = x[on], y[on], k[on], visit[on]
    first, last = (np.sort([f(k[visit == v]) for v in np.unique(visit)]) for f in (np.min, np.max))
    enough = int(np.ceil(MIN_END_SHARE * len(paths)))
    if len(first) < max(enough, MIN_VISITS):
        raise ValueError(f"only {len(first)} of {len(paths)} pit visits follow one line")
    lo, hi = first[enough - 1], last[-enough]
    n = max(2, round((hi - lo) * STEP_M / bin_m))
    inside = (k >= lo) & (k <= hi)
    b = np.minimum(((k[inside] - lo) / (hi - lo) * n).astype(int), n - 1)
    x, y = x[inside], y[inside]
    thick = np.bincount(b, minlength=n) >= MIN_BIN_SAMPLES
    edges = np.diff(np.r_[0, (~thick).astype(int), 0])
    run = np.max(np.flatnonzero(edges == -1) - np.flatnonzero(edges == 1), initial=0) * bin_m
    if run > MAX_THIN_RUN_M:
        raise ValueError(f"{run:.0f} m of the pit lane with too few positions")
    at = np.flatnonzero(thick)
    if len(at) * bin_m < MIN_LANE_M:
        raise ValueError(f"only {len(at) * bin_m:.0f} m that the pit visits have in common")
    return _smooth(*(np.array([np.median(v[b == j]) for j in at]) for v in (x, y)), smooth_m)


def build_pit_lane(location: pa.Table, outline: pa.Table, visits: list[dict], *, session_key: int) -> pa.Table:
    """The pit lane of one session's visits (PIT_LANE_SCHEMA), beside an outline of the same layout and season.

    location: date, driver_number, x, y (OpenF1, decimetres). Raises ValueError with fewer than
    MIN_VISITS usable visits, or where they leave part of the lane uncovered.
    """
    line = outline.sort_by("point")
    ox, oy, os, heading = (line[c].to_numpy() for c in ("x_m", "y_m", "s_m", "heading_rad"))
    paths = [p for p in visit_paths(location, line, visits) if _length(p) >= MIN_LANE_M]
    if len(paths) < MIN_VISITS:
        raise ValueError(f"session {session_key}: {len(paths)} pit visits to draw a lane from")
    lengths = np.array([_length(p) for p in paths])
    middle = np.argsort(lengths)[len(paths) // 4:len(paths) - len(paths) // 4]
    seed = min((paths[j] for j in middle), key=_turning)
    try:
        fx, fy = _smooth(*seed.T, STEP_M)
        for passes in (*[PASSES_M[0]] * GROWING_PASSES, *PASSES_M[1:]):
            fx, fy = _refine(fx, fy, paths, *passes)
    except ValueError as e:
        raise ValueError(f"session {session_key}: {e}") from None

    i = nearest(fx, fy, ox, oy)
    offset = (fx - ox[i]) * -np.sin(heading[i]) + (fy - oy[i]) * np.cos(heading[i])
    m = len(fx)
    s = np.r_[0, np.cumsum(np.hypot(np.diff(fx), np.diff(fy)))]
    keys = {c: pa.array([line[c][0].as_py()] * m, PIT_LANE_SCHEMA.field(c).type) for c in ("circuit_key", "layout_year", "layout_id")}
    return pa.table({
        **keys,
        "method": pa.array([METHOD] * m, pa.string()),
        "session_key": pa.array([session_key] * m, pa.int32()),
        "visits": pa.array([len(paths)] * m, pa.int32()),
        "point": pa.array(np.arange(m), pa.int32()),
        "s_m": s, "x_m": fx, "y_m": fy,
        "track_s_m": os[i], "offset_m": offset,
        "lane_length_m": np.full(m, s[-1]),
        "entry_m": np.full(m, os[i[0]]), "exit_m": np.full(m, os[i[-1]]),
    }, schema=PIT_LANE_SCHEMA)
