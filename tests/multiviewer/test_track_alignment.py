from datetime import timedelta

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc
import pytest
from test_track_crossings import drive, stadium_row

from f1data.multiviewer.track_alignment import (
    ALIGNED_M,
    ALIGNMENT_SCHEMA,
    CARRIED,
    FITTED,
    IDENTITY,
    NONE,
    STRETCH_ALIGNED_M,
    alignment_key,
    layout_id,
    layout_ids,
    session_alignment,
    starting_correction,
)
from f1data.multiviewer.track_crossings import session_crossings
from f1data.multiviewer.track_position import (
    alignment_gaps,
    apply_alignment,
    fit_alignment,
    racing_samples,
)
from f1data.multiviewer.track_segments import centerline_table, segments_table

# What puts the feed on the centerline, as fitted: rotate, then shift.
OFF = (-8.9, 30.0, np.radians(0.4))


@pytest.fixture(scope="module")
def track():
    row = stadium_row()
    return centerline_table(row), segments_table(row)


@pytest.fixture(scope="module")
def session(track):
    return drive(track[0], drivers=[1, 44], laps=2)


def columns(line):
    return (line[c].to_numpy() for c in ("x_m", "y_m", "s_m", "heading_rad"))


def in_feed_frame(location, alignment):
    """The location table as a feed would give it, in a frame that `alignment` corrects."""
    dx, dy, rot = alignment
    x, y = location["x"].to_numpy() / 10 - dx, location["y"].to_numpy() / 10 - dy
    c, s = np.cos(-rot), np.sin(-rot)
    fx, fy = c * x - s * y, s * x + c * y
    return (location.set_column(location.schema.get_field_index("x"), "x", pa.array(np.round(fx * 10).astype(np.int32)))
            .set_column(location.schema.get_field_index("y"), "y", pa.array(np.round(fy * 10).astype(np.int32))))


def xy(location):
    return location["x"].to_numpy() / 10, location["y"].to_numpy() / 10


def with_xy(location, x, y):
    """The location table with these positions, metres."""
    return (location.set_column(location.schema.get_field_index("x"), "x", pa.array(np.round(x * 10).astype(np.int32)))
            .set_column(location.schema.get_field_index("y"), "y", pa.array(np.round(y * 10).astype(np.int32))))


def racing(location):
    x, y = xy(location)
    t = pc.cast(location["date"], pa.int64()).to_numpy() / 1e6
    driver = location["driver_number"].to_numpy()
    keep = np.zeros(len(t), bool)
    for d in np.unique(driver):
        one = driver == d
        keep[one] = racing_samples(t[one], x[one], y[one])
    return x[keep], y[keep]


def prior_row(session_key, alignment, origin=FITTED, layout="", circuit_key=63):
    dx, dy, rot = alignment
    return {"session_key": session_key, "circuit_key": circuit_key, "layout_id": layout, "origin": origin,
            "dx_m": dx, "dy_m": dy, "rotation_rad": rot}


def test_apply_alignment_rotates_then_shifts():
    x, y = apply_alignment([10.0], [0.0], (1.0, 2.0, np.pi / 2))
    assert x[0] == pytest.approx(1.0) and y[0] == pytest.approx(12.0)


def test_fit_recovers_a_shift_and_rotation(track, session):
    line = track[0]
    x, y = racing(in_feed_frame(session[0], OFF))
    assert alignment_gaps(x, y, *columns(line))[0] > 10
    (dx, dy, rot), (gap, worst, on_track) = fit_alignment(x, y, *columns(line))
    assert (dx, dy) == pytest.approx(OFF[:2], abs=0.2)
    assert rot == pytest.approx(OFF[2], abs=np.radians(0.05))
    assert gap < 0.1 and worst < 0.2 and on_track == 1.0


def test_racing_samples_leave_out_slow_held_and_missing_positions():
    t = np.arange(12) * 0.25
    x = 100 + np.r_[np.arange(4) * 12.5, [37.5] * 4, 37.5 + np.arange(1, 5) * 5.0]  # 50 m/s, held, then 20 m/s
    y = np.zeros(12)
    assert racing_samples(t, x, y).tolist() == [False, True, True, False] + [False] * 8
    y[2] = np.nan
    assert not racing_samples(t, x, y)[1:4].any()


def test_too_few_positions_are_neither_measured_nor_fitted(track):
    alignment, gaps = fit_alignment(np.zeros(10), np.zeros(10), *columns(track[0]))
    assert alignment == (0.0, 0.0, 0.0) and np.isnan(gaps).all()


def test_layout_id_follows_the_geometry(track):
    line = track[0]
    assert layout_id(line) == layout_id(line.take(np.arange(line.num_rows)[::-1]))  # order by point, not rows
    moved = line.set_column(line.schema.get_field_index("x_m"), "x_m", pc.add(line["x_m"], 0.5))
    assert layout_id(moved) != layout_id(line)


def test_a_session_in_frame_needs_no_correction(track, session):
    alignment, row = session_alignment(session[0], *track, [], session_key=9000, meeting_key=1229)
    r = row.to_pylist()[0]
    assert row.schema == ALIGNMENT_SCHEMA
    assert alignment == (0.0, 0.0, 0.0)
    assert r["origin"] == NONE and r["fitted_session_key"] is None and r["aligned"]
    assert r["gap_m"] < 0.1 and r["stretch_gap_m"] < 0.2 and r["samples"] > 200


def test_a_session_spent_in_the_pit_lane_isnt_moved_onto_it(track, session):
    # A pit lane 15 m off the bottom straight, driven at 20 m/s up and down for longer than the laps take.
    location = session[0]
    t = np.arange(0, 600, 0.25)
    pit_x, pit_y = 50 + np.abs((20 * t) % 600 - 300), np.full(len(t), -15.0)
    start = location["date"][0].as_py()
    pit = pa.table({
        "date": pa.array([start + timedelta(seconds=float(s)) for s in t], location.schema.field("date").type),
        "driver_number": pa.array(np.full(len(t), 99), pa.int16()),
        "x": pa.array(np.round(pit_x * 10).astype(np.int32)), "y": pa.array(np.round(pit_y * 10).astype(np.int32)),
    })
    both = pa.concat_tables([location, pit])
    x, y = xy(both)
    assert np.median(np.abs(y[(x > 50) & (x < 350)])) > 10  # most positions are in the pit lane
    alignment, row = session_alignment(both, *track, [], session_key=9000, meeting_key=1229)
    assert alignment == (0.0, 0.0, 0.0) and row.to_pylist()[0]["aligned"]


def test_a_stretch_that_doesnt_match_the_layout_is_flagged(track, session):
    # The feed's path runs 8 m off the outline along part of the bottom straight; the rest matches.
    x, y = xy(session[0])
    local = (x > 100) & (x < 300) & (y < 30)
    _, row = session_alignment(with_xy(session[0], x, np.where(local, y - 8, y)), *track, [],
                                       session_key=9000, meeting_key=1229)
    r = row.to_pylist()[0]
    assert r["gap_m"] <= ALIGNED_M and r["stretch_gap_m"] > STRETCH_ALIGNED_M
    assert not r["aligned"] and r["origin"] == NONE


def test_a_discrepancy_is_fitted_on_the_session_that_shows_it(track, session):
    alignment, row = session_alignment(in_feed_frame(session[0], OFF), *track, [], session_key=9000, meeting_key=1229)
    r = row.to_pylist()[0]
    assert r["origin"] == FITTED and r["fitted_session_key"] == 9000 and r["aligned"]
    assert r["raw_gap_m"] > 10 and r["gap_m"] < ALIGNED_M
    assert alignment[:2] == pytest.approx(OFF[:2], abs=0.2)
    assert r["layout_id"] == layout_id(track[0])


def test_a_good_earlier_fit_is_carried(track, session):
    layout = layout_id(track[0])
    prior = [prior_row(8000, OFF, layout=layout)]
    alignment, row = session_alignment(in_feed_frame(session[0], OFF), *track, prior, session_key=9000, meeting_key=1229)
    r = row.to_pylist()[0]
    assert r["origin"] == CARRIED and r["fitted_session_key"] == 8000
    assert alignment == OFF


def test_an_earlier_fit_that_no_longer_holds_is_replaced(track, session):
    layout = layout_id(track[0])
    prior = [prior_row(8000, (0.0, 0.0, 0.0), layout=layout)]
    alignment, row = session_alignment(in_feed_frame(session[0], OFF), *track, prior, session_key=9000, meeting_key=1229)
    assert row.to_pylist()[0]["origin"] == FITTED
    assert alignment[:2] == pytest.approx(OFF[:2], abs=0.2)


def test_a_fit_for_another_layout_is_never_used(track, session):
    prior = [prior_row(8000, OFF, layout="redrawn-layout"), prior_row(8001, OFF, layout=layout_id(track[0]), circuit_key=7)]
    _, row = session_alignment(in_feed_frame(session[0], OFF), *track, prior, session_key=9000, meeting_key=1229)
    assert row.to_pylist()[0]["origin"] == FITTED  # fitted afresh, not carried


def test_a_fit_that_left_its_session_misaligned_is_used_only_without_another():
    good, poor = prior_row(10, (1, 0, 0)) | {"aligned": True}, prior_row(20, (2, 0, 0)) | {"aligned": False}
    assert starting_correction([good, poor], 30)["session_key"] == 10
    assert starting_correction([poor], 30)["session_key"] == 20


def test_a_carried_fit_with_a_mismatched_stretch_is_refitted(track, session):
    # Carried correction: right overall, but the feed's path also runs 8 m off along part of the bottom straight.
    x, y = xy(session[0])
    local = (x > 100) & (x < 300) & (y < 30)
    location = in_feed_frame(with_xy(session[0], x, np.where(local, y - 8, y)), OFF)
    prior = [prior_row(8000, OFF, layout=layout_id(track[0]))]
    _, row = session_alignment(location, *track, prior, session_key=9000, meeting_key=1229)
    r = row.to_pylist()[0]
    assert r["stretch_gap_m"] > STRETCH_ALIGNED_M and not r["aligned"]
    assert r["origin"] == CARRIED  # a refit was tried; it couldn't fix the shape, so the carried one stays


def test_starting_correction_is_the_nearest_earlier_fit():
    rows = [prior_row(k, (k, 0, 0), origin=o) for k, o in ((10, FITTED), (20, FITTED), (25, CARRIED), (40, FITTED))]
    assert starting_correction(rows, 30)["session_key"] == 20
    assert starting_correction(rows, 5)["session_key"] == 10  # none before: the nearest after
    assert starting_correction(rows[2:3], 30) is None


def test_crossings_are_lost_off_frame_and_found_aligned(track, session):
    location, car_data = session
    off_frame = in_feed_frame(location, OFF)
    kwargs = {"session_key": 9000, "meeting_key": 1229}
    truth = session_crossings(location, car_data, *track, **kwargs)
    assert session_crossings(off_frame, car_data, *track, **kwargs).num_rows < truth.num_rows / 2
    alignment, _ = session_alignment(off_frame, *track, [], **kwargs)
    aligned = session_crossings(off_frame, car_data, *track, alignment=alignment, **kwargs)
    assert aligned.num_rows == truth.num_rows
    err = pc.subtract(aligned["speed_fit"], truth["speed_fit"]).cast(pa.int64()).to_numpy(zero_copy_only=False)
    assert np.array_equal(np.isnan(err), pc.is_null(truth["speed_fit"]).to_numpy(zero_copy_only=False))
    assert np.nanmax(np.abs(err)) < 5_000  # µs


def test_layout_ids_per_meeting(track):
    line = track[0]
    other = line.set_column(line.schema.get_field_index("meeting_key"), "meeting_key",
                            pa.array(np.full(line.num_rows, 1300), line.schema.field("meeting_key").type))
    moved = other.set_column(other.schema.get_field_index("x_m"), "x_m", pc.add(other["x_m"], 0.5))
    ids = layout_ids(pa.concat_tables([moved, line.take(np.arange(line.num_rows)[::-1])]))
    assert ids == {1229: layout_id(line), 1300: layout_id(moved)}
    assert layout_ids(line.slice(0, 0)) == {}


def test_alignment_key_is_stable_text():
    assert alignment_key(IDENTITY) == alignment_key((-1e-9, 0.0, -1e-9)) == "0.000,0.000,0.000000"
    assert alignment_key((-9.0, 29.8, 0.0002)) == "-9.000,29.800,0.000200"
    assert alignment_key((-9.0, 29.8, 0.0002)) != alignment_key((-9.0, 29.801, 0.0002))
