"""Track layouts drawn from telemetry, for circuits MultiViewer doesn't have.

MultiViewer has no layout for some circuits (Madring, checked 2026-12-22), and every
segment, alignment, outline and crossing starts from one. This draws a stand-in in
MultiViewer's format, written where MultiViewer's would go, so the rest runs unchanged:

    corners = drawn_corners()[153]                     # hand-kept, from drawn_corners.csv
    layout = drawn_layout(location, laps, corners, session_key=11369, circuit_key=153)
    table = layout_table({"meeting_key": 1294}, layout)   # track_layout.layout_table

How:
1. A seed: one clean, fast lap of one car, from its date_start (the timing line) for its
   lap_duration (seed_lap). Too sparse alone, but enough to put every car's positions in order.
2. The outline of every car's positions along it (outline.build_outline): the path
   the feed is snapped to, every metre.
3. The corners: drawn_corners.csv, kept by hand per circuit and layout_year. Numbers come
   from the FIA circuit map, positions (OpenF1's frame, metres) from the curvature of a
   race's outline; each must sit within CORNER_OFF_M of the line drawn.

The payload marks itself (DRAWN_SOURCE, and the session drawn from) so it can't pass for
MultiViewer's.
"""
import csv
from datetime import datetime
from importlib.resources import files

import numpy as np
import pyarrow as pa

from f1data.track.outline import build_outline
from f1data.track.segments import centerline

# Its table next to MultiViewer's own (multiviewer/track_layout), with the same columns.
DRAWN_LAYOUT_ENDPOINT = "drawn_layout"
DRAWN_SOURCE = "f1data telemetry"
# Hand-kept corners per circuit and layout_year: corner_number, corner_letter, x_m, y_m, source.
CORNERS_FILE = "drawn_corners.csv"

# A seed lap needs at least this many positions, no step longer than this, and is among the
# fastest this share of clean laps (a lap behind the safety car isn't on the racing line).
SEED_MIN_POSITIONS = 200
SEED_MAX_STEP_M = 40.0
SEED_FASTEST_SHARE = 0.2
# A corner further than this from the drawn line is in another frame or on another layout.
CORNER_OFF_M = 15.0


def drawn_corners() -> dict[int, list[dict]]:
    """circuit_key: its corners from CORNERS_FILE (layout_year, corner_number, corner_letter, x_m, y_m, source)."""
    out = {}
    with (files("f1data.track") / CORNERS_FILE).open(encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f):
            out.setdefault(int(r["circuit_key"]), []).append({
                "layout_year": int(r["layout_year"]), "corner_number": int(r["corner_number"]),
                "corner_letter": r["corner_letter"] or None, "x_m": float(r["x_m"]), "y_m": float(r["y_m"]),
                "source": r["source"],
            })
    return out


def corners_for(corners: list[dict], year: int) -> list[dict]:
    """One circuit's rows of drawn_corners() for a meeting in year: its latest layout_year up to year, else the earliest."""
    years = sorted({c["layout_year"] for c in corners})
    chosen = max((y for y in years if y <= year), default=years[0])
    return [c for c in corners if c["layout_year"] == chosen]


def _micros(values) -> np.ndarray:
    return np.asarray(pa.array(values).cast(pa.timestamp("us", tz="UTC")).cast(pa.int64()).to_numpy(zero_copy_only=False))


def seed_lap(location: pa.Table, laps: list[dict]) -> tuple[np.ndarray, np.ndarray]:
    """x, y (metres) of one car's positions over one clean, fast lap, from its date_start.

    laps: OpenF1 laps records of the session (date_start, lap_duration, lap_number,
    is_pit_out_lap, driver_number). ValueError if no lap has positions dense enough.
    """
    clean = [l for l in laps if l.get("lap_duration") and l.get("date_start") and (l.get("lap_number") or 0) > 1
             and not l.get("is_pit_out_lap")]
    if not clean:
        raise ValueError("no clean laps to seed from")
    cut = np.quantile([l["lap_duration"] for l in clean], SEED_FASTEST_SHARE)
    driver = location["driver_number"].to_numpy(zero_copy_only=False)
    t = _micros(location["date"]) / 1e6
    x = location["x"].to_numpy(zero_copy_only=False).astype(float) / 10
    y = location["y"].to_numpy(zero_copy_only=False).astype(float) / 10
    for lap in sorted((l for l in clean if l["lap_duration"] <= cut), key=lambda l: l["lap_duration"]):
        start = datetime.fromisoformat(lap["date_start"]).timestamp()
        on = (driver == lap["driver_number"]) & (t >= start) & (t <= start + lap["lap_duration"])
        on &= np.isfinite(x) & np.isfinite(y) & ~((x == 0) & (y == 0))
        order = np.argsort(t[on], kind="stable")
        lx, ly = x[on][order], y[on][order]
        keep = np.r_[True, (np.diff(lx) != 0) | (np.diff(ly) != 0)]  # held positions repeat
        lx, ly = lx[keep], ly[keep]
        if len(lx) >= SEED_MIN_POSITIONS and np.hypot(np.diff(lx), np.diff(ly)).max() <= SEED_MAX_STEP_M:
            return lx, ly
    raise ValueError(f"no clean lap with {SEED_MIN_POSITIONS} positions and no step over {SEED_MAX_STEP_M} m")


def drawn_layout(location: pa.Table, laps: list[dict], corners: list[dict], *, session_key: int, circuit_key: int) -> dict:
    """A layout in MultiViewer's format (x, y in decimetres, corners with trackPosition, year, circuitKey) from one session.

    location: date, driver_number, x, y (OpenF1, decimetres), every driver: a race. laps: that
    session's OpenF1 laps records. corners: one circuit's rows of drawn_corners(), one layout_year.
    ValueError if the positions can't be drawn or a corner is off the line.
    """
    years = {c["layout_year"] for c in corners}
    if len(years) != 1:
        raise ValueError(f"corners must be of one layout_year; got {sorted(years)}")
    sx, sy = seed_lap(location, laps)
    seed = centerline({"x": (sx * 10).tolist(), "y": (sy * 10).tolist()})
    n = len(seed.s)
    line = pa.table({
        "point": pa.array(np.arange(n), pa.int32()), "s_m": seed.s, "x_m": seed.x, "y_m": seed.y,
        "heading_rad": seed.heading, "lap_length_m": np.full(n, seed.length_m), "method": ["seed"] * n,
    })
    keys = pa.table({"circuit_key": pa.array([circuit_key], pa.int32()), "layout_year": pa.array([years.pop()], pa.int16())})
    outline, _ = build_outline(location, line, keys, (0.0, 0.0, 0.0), session_key=session_key)
    ox, oy = outline["x_m"].to_numpy(), outline["y_m"].to_numpy()
    placed = []
    for c in sorted(corners, key=lambda c: (c["corner_number"], c["corner_letter"] or "")):
        off = float(np.min(np.hypot(ox - c["x_m"], oy - c["y_m"])))
        if off > CORNER_OFF_M:
            raise ValueError(f"T{c['corner_number']}{c['corner_letter'] or ''} is {off:.0f} m off the line drawn")
        corner = {"number": c["corner_number"], "trackPosition": {"x": round(c["x_m"] * 10), "y": round(c["y_m"] * 10)}}
        if c["corner_letter"]:
            corner["letter"] = c["corner_letter"]
        placed.append(corner)
    return {
        "x": np.round(ox * 10).astype(int).tolist(),
        "y": np.round(oy * 10).astype(int).tolist(),
        "corners": placed,
        "year": int(keys["layout_year"][0].as_py()),
        "circuitKey": circuit_key,
        "source": DRAWN_SOURCE,
        "sessionKey": session_key,
    }


def with_drawn(layouts: list[dict], drawn: list[dict]) -> list[dict]:
    """MultiViewer's layout rows, plus the drawn ones of meetings it has none for."""
    have = {r["meeting_key"] for r in layouts}
    return [*layouts, *(r for r in drawn if r["meeting_key"] not in have)]
