"""Where every car was round the lap, sample by sample: one session's OpenF1 positions placed on its centerline.

    placed = session_placements(location, centerline, session_key=9472, meeting_key=1229, alignment=alignment)
    table = session_crossings(placed, car_data, segments)   # f1data.track.crossings

Placing is most of the work of timing crossings, and depends on the centerline only, not on where
its segments start. So it is stored, and a boundary that moves costs only the timing.

Every sample with a time is here, one row per car and sample, also those that couldn't be placed (null): in
the garage, off the track, or without a position. The placing is position.match_to_centerline's.
"""
import numpy as np
import pyarrow as pa
import pyarrow.compute as pc

from f1data.track.alignment import IDENTITY, alignment_key, layout_id
from f1data.track.position import apply_alignment, match_to_centerline

PLACEMENTS_ENDPOINT = "placements"
# Names how positions are placed (match_to_centerline and its constants); bump on any change that moves them.
PLACING = "window-v1"

_TS = pa.timestamp("us", tz="UTC")
PLACEMENTS_SCHEMA = pa.schema([
    ("session_key", pa.int32()),
    ("meeting_key", pa.int32()),
    ("driver_number", pa.int16()),
    # The centerline they are placed on: its method, and the fingerprint of its points (alignment.layout_id).
    ("method", pa.string()),
    ("layout_id", pa.string()),
    ("date", _TS),
    # Metres round the lap from the start, and from the centerline (left of travel positive).
    ("s_m", pa.float64()),
    ("offset_m", pa.float64()),
    ("lap_length_m", pa.float64()),
])


def placements_metadata(layout: str, alignment) -> dict[str, str]:
    """What a session's placements were made with, kept on their file: placements with equal metadata are the same."""
    return {"placing": PLACING, "layout_id": layout, "alignment": alignment_key(alignment)}


def micros(column: pa.ChunkedArray) -> np.ndarray:
    """A timestamp column as whole microseconds."""
    return pc.cast(column, _TS).cast(pa.int64()).to_numpy(zero_copy_only=False)


def sorted_unique(*cols):
    """The columns sorted by all of them (first first), exact duplicate rows dropped."""
    order = np.lexsort(cols[::-1])
    cols = [c[order] for c in cols]
    if len(order) < 2:
        return cols
    keep = np.r_[True, np.any([c[1:] != c[:-1] for c in cols], axis=0)]
    return [c[keep] for c in cols]


def session_placements(
        location: pa.Table,
        centerline: pa.Table,
        *,
        session_key: int,
        meeting_key: int,
        alignment: tuple[float, float, float] = IDENTITY,
    ) -> pa.Table:
    """Every driver's samples placed on the centerline (PLACEMENTS_SCHEMA), in driver and time order.

    location: date, driver_number, x, y (OpenF1, decimetres). centerline: the meeting's rows of
    bronze.track__centerline, one method. alignment: (dx_m, dy_m, rotation_rad) applied to the positions first
    (position.apply_alignment).
    """
    methods = pc.unique(centerline["method"]).to_pylist()
    if len(methods) != 1:
        raise ValueError(f"centerline must hold one method; got {methods}")
    line = centerline.sort_by("point")
    cx, cy, cs, ch = (line[c].to_numpy() for c in ("x_m", "y_m", "s_m", "heading_rad"))
    lap_length = float(line["lap_length_m"][0].as_py())

    loc = location.filter(pc.and_(pc.is_valid(location["date"]), pc.is_valid(location["driver_number"])))
    drivers = loc["driver_number"].to_numpy(zero_copy_only=False)
    us = micros(loc["date"])
    # Seconds from the session's first sample keep float64 precise to well under a microsecond.
    origin_us = int(us.min()) if loc.num_rows else 0
    # A missing coordinate is no position: x = y = 0 to the matcher.
    missing = pc.or_(pc.is_null(loc["x"]), pc.is_null(loc["y"])).to_numpy(zero_copy_only=False)
    x, y = (np.where(missing, 0.0, pc.fill_null(loc[c], 0).to_numpy(zero_copy_only=False) / 10) for c in ("x", "y"))
    rows = []
    for driver in np.unique(drivers):
        one = drivers == driver
        at, px, py = sorted_unique(us[one], x[one], y[one])
        # No position stays x = y = 0, whatever the alignment.
        nowhere = (px == 0) & (py == 0)
        px, py = (np.where(nowhere, 0.0, v) for v in apply_alignment(px, py, alignment))
        s, offset = match_to_centerline((at - origin_us) / 1e6, px, py, cx, cy, cs, ch, lap_length)
        rows.append((np.full(len(at), driver), at, s, offset))
    driver, at, s, offset = (np.concatenate(v) for v in zip(*rows)) if rows else (np.array([]),) * 4
    n = len(driver)
    return pa.table({
        "session_key": pa.array(np.full(n, session_key), pa.int32()),
        "meeting_key": pa.array(np.full(n, meeting_key), pa.int32()),
        "driver_number": pa.array(driver.astype(np.int16), pa.int16()),
        "method": pa.array(methods * n, pa.string()),
        "layout_id": pa.array([layout_id(line)] * n, pa.string()),
        "date": pa.array(at.astype(np.int64), pa.int64()).cast(_TS),
        "s_m": pa.array(s.astype(float), pa.float64(), mask=np.isnan(s.astype(float))),
        "offset_m": pa.array(offset.astype(float), pa.float64(), mask=np.isnan(offset.astype(float))),
        "lap_length_m": pa.array(np.full(n, lap_length), pa.float64()),
    }, schema=PLACEMENTS_SCHEMA)
