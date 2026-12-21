"""Which correction puts a session's positions in the centerline's frame, and the lake row recording it.

OpenF1 positions are snapped to a path of their own, which for some circuits sits in a
different frame from MultiViewer's outline: a shift of metres to tens of metres and a
fraction of a degree (Suzuka 2023-24 ~31 m, Shanghai ~4 m, checked 2026-12-20). Off by
that much, positions fall outside track_position.ON_TRACK_M or onto the wrong part of
the track. One row per session says what was applied:

    layout = layout_id(centerline)
    alignment, row = session_alignment(location, centerline, segments, prior, session_key=9496, meeting_key=1232)
    name = lake_name(multiviewer.SOURCE, ALIGNMENT_ENDPOINT, 2024, session_key=9496)

`prior` is earlier rows of this table for the same circuit and layout_id. A correction is
tied to the layout it was fitted against: layout_id fingerprints the centerline's geometry,
so a layout MultiViewer redraws (whatever its layout_year says) or a new METHOD never
inherits an old one. The decision, per session:
1. Start from the fitted correction of the nearest session before this one (else after
   it), or none if there isn't one.
2. If the positions sit within ALIGNED_M of the line with it, keep it.
3. Otherwise fit afresh (track_position.fit_alignment) and take the fit if it is
   ALIGN_IMPROVE_M nearer; so a discrepancy is patched in the session it is noticed in, and
   later sessions start from that patch.
`aligned` is false when even the chosen correction leaves the positions further than ALIGNED_M off.
"""
import hashlib

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc

from f1data.multiviewer.track_position import alignment_gap, fit_alignment

ALIGNMENT_ENDPOINT = "track_alignment"

# Positions this near the line (median) need no correction. In frame, a snapped feed sits ~0.1 m off.
ALIGNED_M = 1.0
# A fresh fit replaces the starting correction only if it brings the positions this much nearer.
ALIGN_IMPROVE_M = 0.25

NONE = "none"        # no correction
CARRIED = "carried"  # another session's fit, still good
FITTED = "fitted"    # fitted on this session

ALIGNMENT_SCHEMA = pa.schema([
    ("session_key", pa.int32()),
    ("meeting_key", pa.int32()),
    # The layout the correction is for: layout_id changes whenever the centerline's geometry does.
    ("circuit_key", pa.int32()),
    ("layout_year", pa.int16()),
    ("method", pa.string()),
    ("layout_id", pa.string()),
    # none, carried or fitted; and the session the correction was fitted on (null for none).
    ("origin", pa.string()),
    ("fitted_session_key", pa.int32()),
    # Applied to positions in metres: rotate about the origin by rotation_rad, then shift (track_position.apply_alignment).
    ("dx_m", pa.float64()),
    ("dy_m", pa.float64()),
    ("rotation_rad", pa.float64()),
    # Median distance of the positions from the line, uncorrected and corrected (track_position.alignment_gap).
    ("raw_gap_m", pa.float64()),
    ("gap_m", pa.float64()),
    ("aligned", pa.bool_()),
])

IDENTITY = (0.0, 0.0, 0.0)


def layout_id(centerline: pa.Table) -> str:
    """A fingerprint of a centerline's geometry (its points to the centimetre, in order), with its method."""
    line = centerline.sort_by("point")
    xy = np.round(np.c_[line["x_m"].to_numpy(), line["y_m"].to_numpy()] * 100).astype(np.int64)
    digest = hashlib.sha256(xy.tobytes())
    digest.update(str(pc.unique(line["method"]).to_pylist()).encode())
    return digest.hexdigest()[:16]


def starting_correction(prior: list[dict], session_key: int) -> dict | None:
    """The fitted row to start from: the nearest session before session_key, else the nearest after; None if none."""
    fitted = [r for r in prior if r["origin"] == FITTED]
    before = [r for r in fitted if r["session_key"] <= session_key]
    if before:
        return max(before, key=lambda r: r["session_key"])
    return min(fitted, key=lambda r: r["session_key"]) if fitted else None


def choose_alignment(x, y, cx, cy, ch, prior: list[dict], session_key: int) -> dict:
    """The correction for one session's positions (metres): origin, fitted_session_key, dx_m, dy_m, rotation_rad, gaps.

    prior: earlier rows of this table for the same circuit and layout_id (any order).
    """
    raw_gap = alignment_gap(x, y, cx, cy, ch)
    start = starting_correction(prior, session_key)
    if start is None:
        origin, source, alignment, gap = NONE, None, IDENTITY, raw_gap
    else:
        origin, source = CARRIED, start["session_key"]
        alignment = (start["dx_m"], start["dy_m"], start["rotation_rad"])
        gap = alignment_gap(x, y, cx, cy, ch, alignment)
    if not gap <= ALIGNED_M:  # also when NaN: no positions
        fitted, fitted_gap = fit_alignment(x, y, cx, cy, ch)
        if fitted_gap < gap - ALIGN_IMPROVE_M:
            origin, source, alignment, gap = FITTED, session_key, fitted, fitted_gap
    if origin == CARRIED and source == session_key:  # this session's own earlier fit, kept
        origin = FITTED
    return {
        "origin": origin, "fitted_session_key": source,
        "dx_m": alignment[0], "dy_m": alignment[1], "rotation_rad": alignment[2],
        "raw_gap_m": raw_gap, "gap_m": gap, "aligned": bool(gap <= ALIGNED_M),
    }


def session_alignment(
        location: pa.Table,
        centerline: pa.Table,
        segments: pa.Table,
        prior: list[dict],
        *,
        session_key: int,
        meeting_key: int,
    ) -> tuple[tuple[float, float, float], pa.Table]:
    """The correction for a session ((dx_m, dy_m, rotation_rad), for session_crossings) and its row (ALIGNMENT_SCHEMA).

    location: x, y (OpenF1, decimetres), every driver. prior: rows of this table for the
    same circuit_key and layout_id (layout_id(centerline)); rows for any other are ignored.
    """
    line = centerline.sort_by("point")
    layout = layout_id(line)
    circuit_key = pc.unique(segments["circuit_key"]).to_pylist()[0]
    prior = [r for r in prior if r["layout_id"] == layout and r["circuit_key"] == circuit_key]
    x = pc.fill_null(location["x"], 0).to_numpy(zero_copy_only=False) / 10
    y = pc.fill_null(location["y"], 0).to_numpy(zero_copy_only=False) / 10
    cx, cy, ch = (line[c].to_numpy() for c in ("x_m", "y_m", "heading_rad"))
    chosen = choose_alignment(x, y, cx, cy, ch, prior, session_key)
    row = {
        "session_key": session_key, "meeting_key": meeting_key, "circuit_key": circuit_key,
        "layout_year": pc.unique(segments["layout_year"]).to_pylist()[0],
        "method": pc.unique(line["method"]).to_pylist()[0], "layout_id": layout, **chosen,
    }
    for gap in ("raw_gap_m", "gap_m"):
        if np.isnan(row[gap]):
            row[gap] = None
    alignment = (chosen["dx_m"], chosen["dy_m"], chosen["rotation_rad"])
    return alignment, pa.Table.from_pylist([row], schema=ALIGNMENT_SCHEMA)
