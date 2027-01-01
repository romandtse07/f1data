"""Every pass of a segment boundary in one session, per driver, timed three ways.

One session's placements (f1data.track.placements: its OpenF1 positions on the meeting's centerline), its
car_data (as read from the lake) and the meeting's segments (bronze.track__segments, of the same
method) go in; one row per pass comes out:

    table = session_crossings(placed, car_data, segments, session_key=9472, meeting_key=1229)
    name = lake_name(track.SOURCE, CROSSINGS_ENDPOINT, 2024, session_key=9472)

The boundaries are the segments' starts, so `segment` names the corner or straight a pass
enters. Timing is position.crossing_times'; see research/track_position/position.md for the methods. Laps are
assigned downstream (dbt), from OpenF1 laps.
"""
import hashlib
from collections import defaultdict

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc

from f1data.track.placements import micros, sorted_unique
from f1data.track.position import crossing_times

CROSSINGS_ENDPOINT = "crossings"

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
    # When the car passed it: three estimates (position.crossing_times); the fits can be null.
    ("linear", _TS),
    ("speed_fit", _TS),
    ("position_fit", _TS),
])


def boundaries_id(segments: list[dict]) -> str:
    """A fingerprint of where one meeting's segments (segment, start_m) start, to the millimetre.

    Crossings need timing again when it changes. Labels and kinds aren't in it: they don't.
    """
    starts = sorted((int(g["segment"]), f"{g['start_m']:.3f}") for g in segments)
    return hashlib.sha256(str(starts).encode()).hexdigest()[:16]


def boundaries_ids(segments: list[dict]) -> dict[int, str]:
    """meeting_key: boundaries_id for every meeting in rows of bronze.track__segments (one method)."""
    of_meeting = defaultdict(list)
    for g in segments:
        of_meeting[g["meeting_key"]].append(g)
    return {meeting: boundaries_id(rows) for meeting, rows in of_meeting.items()}


def crossings_metadata(method: str, placed: dict[str, str], boundaries: str) -> dict[str, str]:
    """What a session's crossings were computed with, kept on their file.

    placed: the metadata of the placements they were timed from (placements_metadata).
    """
    return {"method": method, **placed, "boundaries": boundaries}


def _one(table: pa.Table, column: str, what: str):
    values = pc.unique(table[column]).to_pylist()
    if len(values) != 1:
        raise ValueError(f"{what} must hold one {column}; got {values}")
    return values[0]


def session_crossings(
        placed: pa.Table,
        car_data: pa.Table | None,
        segments: pa.Table,
        *,
        session_key: int,
        meeting_key: int,
    ) -> pa.Table:
    """One row per boundary pass of every driver in the session (CROSSINGS_SCHEMA), in driver and time order.

    placed: the session's placements (session_placements). car_data: date, driver_number, speed (km/h), or None
    if the session has none. segments: the meeting's rows of their bronze table, of the placements' method.
    A driver with no car_data still gets passes, without speed_fit.
    """
    method = _one(segments, "method", "segments")
    if placed.num_rows and _one(placed, "method", "placements") != method:
        raise ValueError(f"placements method {placed['method'][0].as_py()!r} but segments method {method!r}")
    circuit_key = _one(segments, "circuit_key", "segments")
    layout_year = _one(segments, "layout_year", "segments")
    starts = segments.sort_by("start_m")
    at_m = starts["start_m"].to_numpy().astype(float)
    segment_of = starts["segment"].to_numpy()

    driver_of = placed["driver_number"].to_numpy(zero_copy_only=False)
    at_us = micros(placed["date"])
    s, offset = (pc.fill_null(placed[c], np.nan).to_numpy(zero_copy_only=False) for c in ("s_m", "offset_m"))
    lap_length = float(placed["lap_length_m"][0].as_py()) if placed.num_rows else 0.0
    # Seconds from the session's first sample keep float64 precise to well under a microsecond.
    origin_us = int(at_us.min()) if placed.num_rows else 0
    car_driver, car_t, car_v = (np.array([]),) * 3
    if car_data is not None:
        car = car_data.filter(pc.and_(
            pc.and_(pc.is_valid(car_data["date"]), pc.is_valid(car_data["driver_number"])),
            pc.is_valid(car_data["speed"]),
        ))
        car_driver = car["driver_number"].to_numpy(zero_copy_only=False)
        car_t = (micros(car["date"]) - origin_us) / 1e6
        car_v = car["speed"].to_numpy(zero_copy_only=False) / 3.6

    rows = {name: [] for name in ("driver_number", "segment", "at_m", "linear", "speed_fit", "position_fit")}
    for driver in np.unique(driver_of):
        one = driver_of == driver
        tc, v = sorted_unique(car_t[car_driver == driver], car_v[car_driver == driver])
        passes = crossing_times((at_us[one] - origin_us) / 1e6, s[one], offset[one], tc, v, lap_length, at_m)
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
