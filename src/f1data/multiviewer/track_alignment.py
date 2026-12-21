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
   it), preferring ones that left their session aligned; none if there isn't one.
2. If the positions are aligned with it (below), keep it.
3. Otherwise fit afresh (track_position.fit_alignment) and take the fit if it is aligned,
   or ALIGN_IMPROVE_M nearer (median) with no fewer positions on track; so a discrepancy is patched
   in the session it is noticed in, and later sessions start from that patch.
Sessions computed at the same time don't see each other's fits: each fits its own until
one of them is in the table.
Only positions at racing speed count (track_position.racing_samples): the pit lane, a parallel
path, would otherwise pass for the track in a session spent mostly in it (qualifying).
`aligned` is false when even the chosen correction leaves the positions further than ALIGNED_M
off overall, or STRETCH_ALIGNED_M off over some stretch of the lap: a layout whose shape
differs from the track driven, which a shift and rotation can't fix (Shanghai, 2026-12-20).
"""
import hashlib
from itertools import pairwise

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc

from f1data.multiviewer.track_position import (
    alignment_gaps,
    fit_alignment,
    racing_samples,
)

ALIGNMENT_ENDPOINT = "track_alignment"

# Positions this near the line (median) need no correction. In frame, a snapped feed sits ~0.1 m off.
ALIGNED_M = 1.0
# No stretch of the lap (track_position.STRETCH_M) may sit further off than this; in frame the worst is under 1 m.
STRETCH_ALIGNED_M = 3.0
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
    # Distance of racing positions from the line (track_position.alignment_gaps): median uncorrected,
    # median corrected, the worst stretch's median corrected, and the share within ON_TRACK_M corrected;
    # null with too few positions.
    ("raw_gap_m", pa.float64()),
    ("gap_m", pa.float64()),
    ("stretch_gap_m", pa.float64()),
    ("on_track_share", pa.float64()),
    ("samples", pa.int32()),
    ("aligned", pa.bool_()),
])

IDENTITY = (0.0, 0.0, 0.0)


def alignment_key(alignment) -> str:
    """A correction as text, to the millimetre and microradian: crossings computed with equal keys are the same.

    Crossings computed before alignment existed were computed with IDENTITY.
    """
    dx, dy, rot = (0.0 if abs(v) < 5e-7 else v for v in alignment)  # no "-0.000"
    return f"{dx:.3f},{dy:.3f},{rot:.6f}"


def layout_id(centerline: pa.Table) -> str:
    """A fingerprint of a centerline's geometry (its points to the centimetre, in order), with its method."""
    line = centerline.sort_by("point")
    xy = np.round(np.c_[line["x_m"].to_numpy(), line["y_m"].to_numpy()] * 100).astype(np.int64)
    digest = hashlib.sha256(xy.tobytes())
    digest.update(str(pc.unique(line["method"]).to_pylist()).encode())
    return digest.hexdigest()[:16]


def layout_ids(centerline: pa.Table) -> dict[int, str]:
    """meeting_key: layout_id for every meeting in rows of bronze_multiviewer.track_centerline (one method)."""
    line = centerline.sort_by([("meeting_key", "ascending"), ("point", "ascending")])
    meetings = line["meeting_key"].to_numpy(zero_copy_only=False)
    if not len(meetings):
        return {}
    starts = np.r_[0, np.flatnonzero(meetings[1:] != meetings[:-1]) + 1, len(meetings)]
    return {int(meetings[a]): layout_id(line.slice(a, b - a)) for a, b in pairwise(starts)}


def starting_correction(prior: list[dict], session_key: int) -> dict | None:
    """The fitted row to start from: the nearest session before session_key, else the nearest after; None if none.

    Rows whose session ended up aligned come first; a fit that didn't is used only without one.
    """
    fitted = [r for r in prior if r["origin"] == FITTED]
    fitted = [r for r in fitted if r.get("aligned")] or fitted
    before = [r for r in fitted if r["session_key"] <= session_key]
    if before:
        return max(before, key=lambda r: r["session_key"])
    return min(fitted, key=lambda r: r["session_key"]) if fitted else None


def choose_alignment(x, y, cx, cy, cs, ch, prior: list[dict], session_key: int) -> dict:
    """The correction for one session: origin, fitted_session_key, dx_m, dy_m, rotation_rad, the gaps, aligned.

    x, y: the session's racing positions (track_position.racing_samples), metres.
    prior: earlier rows of this table for the same circuit and layout_id (any order).
    """
    raw_gap, _, _ = alignment_gaps(x, y, cx, cy, cs, ch)
    start = starting_correction(prior, session_key)
    if start is None:
        origin, source, alignment = NONE, None, IDENTITY
    else:
        origin, source = CARRIED, start["session_key"]
        alignment = (start["dx_m"], start["dy_m"], start["rotation_rad"])
    gaps = alignment_gaps(x, y, cx, cy, cs, ch, alignment)
    if not np.isnan(gaps[0]) and not _aligned(gaps):  # too few positions: neither checked nor fitted
        fitted, fitted_gaps = fit_alignment(x, y, cx, cy, cs, ch)
        # Not the worst stretch: uncorrected, a shifted layout is evenly off and its worst stretch can look better.
        nearer = fitted_gaps[0] < gaps[0] - ALIGN_IMPROVE_M and fitted_gaps[2] >= gaps[2]
        if _aligned(fitted_gaps) or nearer:
            origin, source, alignment, gaps = FITTED, session_key, fitted, fitted_gaps
    if origin == CARRIED and source == session_key:  # this session's own earlier fit, kept
        origin = FITTED
    return {
        "origin": origin, "fitted_session_key": source,
        "dx_m": alignment[0], "dy_m": alignment[1], "rotation_rad": alignment[2],
        "raw_gap_m": raw_gap, "gap_m": gaps[0], "stretch_gap_m": gaps[1], "on_track_share": gaps[2],
        "aligned": _aligned(gaps),
    }


def _aligned(gaps) -> bool:
    """Median within ALIGNED_M and no stretch beyond STRETCH_ALIGNED_M (a NaN stretch, too few positions per stretch, passes)."""
    return bool(gaps[0] <= ALIGNED_M and not gaps[1] > STRETCH_ALIGNED_M)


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

    location: date, driver_number, x, y (OpenF1, decimetres), every driver. prior: rows of this table for the
    same circuit_key and layout_id (layout_id(centerline)); rows for any other are ignored.
    """
    line = centerline.sort_by("point")
    layout = layout_id(line)
    circuit_key = pc.unique(segments["circuit_key"]).to_pylist()[0]
    prior = [r for r in prior if r["layout_id"] == layout and r["circuit_key"] == circuit_key]
    x, y = _racing_positions(location)
    cx, cy, cs, ch = (line[c].to_numpy() for c in ("x_m", "y_m", "s_m", "heading_rad"))
    chosen = choose_alignment(x, y, cx, cy, cs, ch, prior, session_key)
    row = {
        "session_key": session_key, "meeting_key": meeting_key, "circuit_key": circuit_key,
        "layout_year": pc.unique(segments["layout_year"]).to_pylist()[0],
        "method": pc.unique(line["method"]).to_pylist()[0], "layout_id": layout, "samples": len(x), **chosen,
    }
    for gap in ("raw_gap_m", "gap_m", "stretch_gap_m", "on_track_share"):
        if np.isnan(row[gap]):
            row[gap] = None
    alignment = (chosen["dx_m"], chosen["dy_m"], chosen["rotation_rad"])
    return alignment, pa.Table.from_pylist([row], schema=ALIGNMENT_SCHEMA)


def _racing_positions(location: pa.Table):
    """Every car's racing positions (track_position.racing_samples) in metres, as x, y."""
    loc = location.filter(pc.and_(pc.is_valid(location["date"]), pc.is_valid(location["driver_number"])))
    loc = loc.sort_by([("driver_number", "ascending"), ("date", "ascending")])
    driver = loc["driver_number"].to_numpy(zero_copy_only=False)
    t = pc.cast(loc["date"], pa.timestamp("us", tz="UTC")).cast(pa.int64()).to_numpy(zero_copy_only=False) / 1e6
    x = pc.fill_null(loc["x"], 0).to_numpy(zero_copy_only=False) / 10
    y = pc.fill_null(loc["y"], 0).to_numpy(zero_copy_only=False) / 10
    keep = np.zeros(len(t), bool)
    for d in np.unique(driver):
        one = np.flatnonzero(driver == d)
        keep[one] = racing_samples(t[one] - t[one[0]], x[one], y[one])
    return x[keep], y[keep]
