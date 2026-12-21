"""Every pass of a segment boundary in one session, per driver, timed three ways.

One session's OpenF1 location and car_data (as read from their lake files) and its
meeting's centerline and segments (bronze_multiviewer.track_centerline and .track_segments,
one method) go in; one row per pass comes out:

    table = session_crossings(location, car_data, centerline, segments, session_key=9472, meeting_key=1229)
    name = lake_name(multiviewer.SOURCE, CROSSINGS_ENDPOINT, 2024, session_key=9472)

The boundaries are the segments' starts, so `segment` names the corner or straight a pass
enters. Placing and timing are track_position's (match_to_centerline, crossing_times); see
track_position.md for the methods. Laps are assigned downstream (dbt), from OpenF1 laps.
Positions are first moved into the centerline's frame by `alignment` (track_alignment
chooses it), where the feed's frame differs.
"""
import numpy as np
import pyarrow as pa
import pyarrow.compute as pc

from f1data.multiviewer.track_position import (
    apply_alignment,
    crossing_times,
    match_to_centerline,
)

CROSSINGS_ENDPOINT = "track_crossings"

_TS = pa.timestamp("us", tz="UTC")
CROSSINGS_SCHEMA = pa.schema([
    ("session_key", pa.int32()),
    ("meeting_key", pa.int32()),
    ("driver_number", pa.int16()),
    # The layout and method the centerline and segments came from (track_segments).
    ("circuit_key", pa.int32()),
    ("layout_year", pa.int16()),
    ("method", pa.string()),
    # The segment whose start this is, and that start, metres along the lap.
    ("segment", pa.int16()),
    ("at_m", pa.float64()),
    # When the car passed it: three estimates (track_position.crossing_times); the fits can be null.
    ("linear", _TS),
    ("speed_fit", _TS),
    ("position_fit", _TS),
])


def _one(table: pa.Table, column: str, what: str):
    values = pc.unique(table[column]).to_pylist()
    if len(values) != 1:
        raise ValueError(f"{what} must hold one {column}; got {values}")
    return values[0]


def _micros(column: pa.ChunkedArray) -> np.ndarray:
    return pc.cast(column, pa.timestamp("us", tz="UTC")).cast(pa.int64()).to_numpy(zero_copy_only=False)


def _driver_samples(loc: pa.Table, car: pa.Table, origin_us: int):
    """Per driver: (t, x, y, tc, speed) in seconds after origin_us, metres and m/s, time-ordered, duplicates dropped."""
    loc_driver = loc["driver_number"].to_numpy(zero_copy_only=False)
    loc_t = (_micros(loc["date"]) - origin_us) / 1e6
    # A missing coordinate is no position: x = y = 0 to the matcher.
    missing = pc.or_(pc.is_null(loc["x"]), pc.is_null(loc["y"])).to_numpy(zero_copy_only=False)
    loc_x = np.where(missing, 0.0, pc.fill_null(loc["x"], 0).to_numpy(zero_copy_only=False) / 10)
    loc_y = np.where(missing, 0.0, pc.fill_null(loc["y"], 0).to_numpy(zero_copy_only=False) / 10)
    car_driver = car["driver_number"].to_numpy(zero_copy_only=False)
    car_t = (_micros(car["date"]) - origin_us) / 1e6
    car_v = car["speed"].to_numpy(zero_copy_only=False) / 3.6

    for driver in np.unique(loc_driver):
        t, x, y = _sorted_unique(loc_t[loc_driver == driver], loc_x[loc_driver == driver], loc_y[loc_driver == driver])
        tc, v = _sorted_unique(car_t[car_driver == driver], car_v[car_driver == driver])
        yield int(driver), t, x, y, tc, v


def _sorted_unique(*cols):
    """The columns sorted by all of them (first first), exact duplicate rows dropped."""
    order = np.lexsort(cols[::-1])
    cols = [c[order] for c in cols]
    if len(order) < 2:
        return cols
    keep = np.r_[True, np.any([c[1:] != c[:-1] for c in cols], axis=0)]
    return [c[keep] for c in cols]


def session_crossings(
        location: pa.Table,
        car_data: pa.Table | None,
        centerline: pa.Table,
        segments: pa.Table,
        *,
        session_key: int,
        meeting_key: int,
        alignment: tuple[float, float, float] = (0.0, 0.0, 0.0),
    ) -> pa.Table:
    """One row per boundary pass of every driver in the session (CROSSINGS_SCHEMA), in driver and time order.

    location: date, driver_number, x, y (OpenF1, decimetres); car_data: date, driver_number,
    speed (km/h), or None if the session has none; centerline and segments: the meeting's rows of their bronze tables, one method.
    A driver with no car_data still gets passes, without speed_fit. alignment: (dx_m, dy_m,
    rotation_rad) applied to the positions first (track_position.apply_alignment).
    """
    method = _one(centerline, "method", "centerline")
    if _one(segments, "method", "segments") != method:
        raise ValueError(f"centerline method {method!r} but segments method {_one(segments, 'method', 'segments')!r}")
    circuit_key = _one(segments, "circuit_key", "segments")
    layout_year = _one(segments, "layout_year", "segments")

    line = centerline.sort_by("point")
    cx, cy, cs, ch = (line[c].to_numpy() for c in ("x_m", "y_m", "s_m", "heading_rad"))
    lap_length = float(line["lap_length_m"][0].as_py())
    starts = segments.sort_by("start_m")
    at_m = starts["start_m"].to_numpy().astype(float)
    segment_of = starts["segment"].to_numpy()

    if car_data is None:
        car_data = pa.table({
            "date": pa.array([], _TS), "driver_number": pa.array([], pa.int16()), "speed": pa.array([], pa.int16()),
        })
    loc = location.filter(pc.and_(pc.is_valid(location["date"]), pc.is_valid(location["driver_number"])))
    car = car_data.filter(pc.and_(
        pc.and_(pc.is_valid(car_data["date"]), pc.is_valid(car_data["driver_number"])),
        pc.is_valid(car_data["speed"]),
    ))
    # Seconds from the session's first sample keep float64 precise to well under a microsecond.
    origin_us = int(_micros(loc["date"]).min()) if loc.num_rows else 0
    rows = {name: [] for name in ("driver_number", "segment", "at_m", "linear", "speed_fit", "position_fit")}
    for driver, t, x, y, tc, v in _driver_samples(loc, car, origin_us):
        # No position stays x = y = 0 to the matcher, whatever the alignment.
        missing = (x == 0) & (y == 0)
        x, y = apply_alignment(x, y, alignment)
        x, y = np.where(missing, 0.0, x), np.where(missing, 0.0, y)
        s, offset = match_to_centerline(t, x, y, cx, cy, cs, ch, lap_length)
        passes = crossing_times(t, s, offset, tc, v, lap_length, at_m)
        b = passes["boundary"]
        rows["driver_number"].append(np.full(len(b), driver))
        rows["segment"].append(segment_of[b])
        rows["at_m"].append(at_m[b])
        for method_name in ("linear", "speed_fit", "position_fit"):
            rows[method_name].append(passes[method_name])

    n = sum(len(d) for d in rows["driver_number"])
    cat = {k: (np.concatenate(v) if v else np.array([])) for k, v in rows.items()}

    def times(seconds):
        us = np.round(seconds * 1e6) + origin_us
        nan = np.isnan(us)
        return pa.array(np.where(nan, 0, us).astype(np.int64), pa.int64(), mask=nan).cast(_TS)

    return pa.table({
        "session_key": pa.array(np.full(n, session_key), pa.int32()),
        "meeting_key": pa.array(np.full(n, meeting_key), pa.int32()),
        "driver_number": pa.array(cat["driver_number"].astype(np.int16), pa.int16()),
        "circuit_key": pa.array([circuit_key] * n, pa.int32()),
        "layout_year": pa.array([layout_year] * n, pa.int16()),
        "method": pa.array([method] * n, pa.string()),
        "segment": pa.array(cat["segment"].astype(np.int16), pa.int16()),
        "at_m": pa.array(cat["at_m"].astype(float), pa.float64()),
        "linear": times(cat["linear"].astype(float)),
        "speed_fit": times(cat["speed_fit"].astype(float)),
        "position_fit": times(cat["position_fit"].astype(float)),
    }, schema=CROSSINGS_SCHEMA)
