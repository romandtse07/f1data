from datetime import timedelta

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc
import pytest
from test_track_crossings import drive, stadium_row

from f1data.track.alignment import IDENTITY, layout_id
from f1data.track.crossings import session_crossings
from f1data.track.outline import (
    METHOD,
    OUTLINE_SCHEMA,
    build_outline,
    build_sessions,
    choose_outline,
    fallback_tables,
    moving_samples,
    outline_tables,
    to_outline_distance,
)
from f1data.track.position import alignment_gaps
from f1data.track.segments import (
    CENTERLINE_SCHEMA,
    SEGMENTS_SCHEMA,
    centerline_table,
    segments_table,
)

# How far the feed's path bulges from MultiViewer's along part of the first straight.
BULGE_M = 6.0


@pytest.fixture(scope="module")
def track():
    row = stadium_row()
    return centerline_table(row), segments_table(row)


def bulged(line):
    """The centerline with most of the first straight (y = 0, x 20-380) pushed BULGE_M outwards, smoothly."""
    x, y = line["x_m"].to_numpy(), line["y_m"].to_numpy()
    on = (y < 1) & (x > 20) & (x < 380)
    push = np.where(on, np.sin(np.pi * (x - 20) / 360) ** 2, 0.0) * BULGE_M
    return line.set_column(line.schema.get_field_index("y_m"), "y_m", pa.array(y - push))


@pytest.fixture(scope="module")
def race(track):
    """A race on the bulged path, sampled densely enough to fill every metre."""
    location, car_data = drive(bulged(track[0]), drivers=list(range(1, 9)), laps=2, rate_hz=50.0)
    return location, car_data


@pytest.fixture(scope="module")
def built(track, race):
    line, segments = track
    return build_outline(race[0], line, segments, IDENTITY, session_key=9473)


def xy(line):
    return line["x_m"].to_numpy(), line["y_m"].to_numpy()


def test_the_outline_follows_the_feed_not_multiviewer(track, race, built):
    line, _ = track
    outline, gaps = built
    assert outline.schema == OUTLINE_SCHEMA
    feed_x, feed_y = xy(bulged(line))
    ox, oy = xy(outline)
    # Mid-bulge (x = 200 on the first straight) the outline is BULGE_M off MultiViewer's line, on the feed's.
    mid = np.argmin(np.hypot(ox - 200, oy + BULGE_M))
    assert oy[mid] == pytest.approx(-BULGE_M, abs=0.3)
    nearest = np.min(np.hypot(ox[:, None] - feed_x[None, :], oy[:, None] - feed_y[None, :]), axis=1)
    assert np.median(nearest) < 0.4
    # Positions at racing speed sit on it, the whole way round.
    assert gaps[0] < 0.3 and gaps[1] < 0.5 and gaps[2] > 0.99
    assert set(outline["layout_id"].to_pylist()) == {layout_id(line)}
    assert set(outline["session_key"].to_pylist()) == {9473}
    assert set(outline["method"].to_pylist()) == {METHOD}


def test_multiviewer_leaves_bulged_positions_off_its_line(track, race):
    line, _ = track
    loc = race[0]
    x, y = loc["x"].to_numpy() / 10, loc["y"].to_numpy() / 10
    _, worst, _ = alignment_gaps(x, y, *(line[c].to_numpy() for c in ("x_m", "y_m", "s_m", "heading_rad")))
    assert worst > 2.0  # what the outline fixes; in frame a stretch is under 1 m


def test_segments_keep_their_corners_and_tile_the_outline(track, built):
    line, segments = track
    outline, _ = built
    new_line, new_segments = outline_tables(outline, line, segments)
    assert new_line.schema == CENTERLINE_SCHEMA and new_segments.schema == SEGMENTS_SCHEMA
    assert set(new_line["method"].to_pylist()) == {METHOD} == set(new_segments["method"].to_pylist())
    assert new_line["meeting_key"].to_pylist()[0] == line["meeting_key"][0].as_py()
    for col in ("segment", "kind", "label", "corner_number", "direction", "turn_deg"):
        assert new_segments[col].to_pylist() == segments.sort_by("segment")[col].to_pylist()
    start, end = new_segments["start_m"].to_numpy(), new_segments["end_m"].to_numpy()
    length = np.float32(outline["lap_length_m"][0].as_py())
    assert start[0] == 0 and end[-1] == length
    assert (start[1:] == end[:-1]).all() and (end > start).all()
    assert set(new_segments["lap_length_m"].to_pylist()) == {length}
    for row in new_segments.filter(pc.equal(new_segments["kind"], "corner")).to_pylist():
        if row["apex_m"] is not None:
            assert row["start_m"] <= row["apex_m"] < row["end_m"]


def test_last_segment_reaches_the_outline_end_even_if_mapped_short(track, built, monkeypatch):
    """MultiViewer's float32 lap end can map to just under the outline's length (seen 2026-12-23, 0.5 mm):
    segment_times then never closes the last segment, so the end is pinned whatever the mapping gives."""
    line, segments = track
    outline, _ = built
    from f1data.track import outline as outline_module
    real = outline_module.to_outline_distance
    monkeypatch.setattr(outline_module, "to_outline_distance", lambda m, o: real(m, o) * 0.999)
    _, new_segments = outline_tables(outline, line, segments)
    assert new_segments["end_m"].to_numpy()[-1] == new_segments["lap_length_m"].to_numpy()[-1]


def test_distances_map_ends_to_ends_and_keep_order(built):
    outline, _ = built
    layout_length = outline["layout_lap_length_m"][0].as_py()
    length = outline["lap_length_m"][0].as_py()
    m = np.linspace(0, layout_length, 500)
    out = to_outline_distance(m, outline)
    assert out[0] == 0 and out[-1] == length
    assert (np.diff(out) >= 0).all()
    # Off the bulge, distances barely change: the paths are the same length there.
    assert to_outline_distance([50.0], outline)[0] == pytest.approx(50.0, abs=0.5)


def test_crossings_on_the_outline_time_every_boundary(track, race, built):
    line, segments = track
    new_line, new_segments = outline_tables(built[0], line, segments)
    location, car_data = race
    one = pc.equal(location["driver_number"], 1)
    out = session_crossings(location.filter(one), car_data.filter(pc.equal(car_data["driver_number"], 1)),
                            new_line, new_segments, session_key=9473, meeting_key=1229)
    assert set(out["method"].to_pylist()) == {METHOD}
    # Two laps: every boundary at least twice but the ones the run starts or ends inside.
    counts = np.bincount(out["segment"].to_numpy())[1:]
    assert len(counts) == new_segments.num_rows and counts.min() >= 1 and np.sum(counts >= 2) >= len(counts) - 2


def test_too_few_positions_somewhere_is_no_outline(track, race):
    line, segments = track
    location = race[0]
    x = location["x"].to_numpy() / 10
    # No positions round the second bend (x > 410 m): no outline rather than a shortcut.
    keep = ~(x > 410)
    with pytest.raises(ValueError, match="too few positions"):
        build_outline(location.filter(pa.array(keep)), line, segments, IDENTITY, session_key=9473)


def with_pit_lane(location, passes):
    """The race plus cars at 20 m/s in a pit lane, a line 15 m inside the first straight."""
    start = pc.min(location["date"]).as_py()
    rows = [{"date": start + timedelta(seconds=0.25 * i), "driver_number": 50 + p,
             "x": round((10 + p % 5 + 5 * i) * 10), "y": 150} for p in range(passes) for i in range(76)]
    return pa.concat_tables([location, pa.Table.from_pylist(rows, schema=location.schema)])


def test_the_pit_lane_does_not_pull_the_outline(track, race, built):
    # Far more cars in the pit lane than on track, beside a straight taken at racing speed.
    outline, gaps = build_outline(with_pit_lane(race[0], 200), *track, IDENTITY, session_key=9473)
    ox, oy = xy(outline)
    bx, by = xy(built[0])
    off = np.min(np.hypot(ox[:, None] - bx[None, :], oy[:, None] - by[None, :]), axis=1)
    assert off.max() < 0.5
    assert gaps[1] < 0.5


def test_a_few_fast_cars_leaving_the_pits_do_not_pull_a_slow_stretch(track, monkeypatch):
    # The field at 20 m/s round the lap, and six cars at 40 m/s on a line 15 m inside the first straight.
    # Nobody races on this track, so the check that the cars raced on the outline has nothing to go by.
    monkeypatch.setattr("f1data.track.outline.MAX_STRETCH_GAP_M", np.inf)
    line, segments = track
    field, _ = drive(line, drivers=list(range(1, 9)), laps=2, rate_hz=200.0)
    first = pc.min(field["date"]).as_py()
    slowed = [first + 2.5 * (d - first) for d in field["date"].to_pylist()]
    field = field.set_column(field.schema.get_field_index("date"), "date", pa.array(slowed, field["date"].type))
    # Enough of them to go by on their own in a bin, if it weren't for the field's share (MIN_FAST_SHARE).
    rows = [{"date": first + timedelta(seconds=0.02 * i), "driver_number": 50 + p, "x": round((60 + 0.13 * p + 0.8 * i) * 10),
             "y": 150} for p in range(6) for i in range(350)]
    outline, _ = build_outline(pa.concat_tables([field, pa.Table.from_pylist(rows, schema=field.schema)]),
                               line, segments, IDENTITY, session_key=9473)
    x, y = xy(outline)
    assert np.abs(y[(x > 60) & (x < 340) & (y < 50)]).max() < 0.5


def test_cars_in_the_pit_lane_do_not_fill_a_gap_in_the_racing(track, race, built):
    # Hardly any racing positions for a few metres of the straight, but plenty either side to tell who is in the pits.
    location = race[0]
    x, y = location["x"].to_numpy() / 10, location["y"].to_numpy() / 10
    missing = (y < 5) & (x > 190) & (x < 210) & (location["driver_number"].to_numpy() > 1)
    outline, _ = build_outline(with_pit_lane(location.filter(pa.array(~missing)), 60), *track, IDENTITY, session_key=9473)
    ox, oy = xy(outline)
    bx, by = xy(built[0])
    off = np.min(np.hypot(ox[:, None] - bx[None, :], oy[:, None] - by[None, :]), axis=1)
    assert off.max() < 0.5


def test_an_outline_the_cars_did_not_race_on_is_refused(track, race):
    # Most of the race's positions on the straight are missing, too few per bin to count alone: the pit lane wins.
    location = race[0]
    x, y = location["x"].to_numpy() / 10, location["y"].to_numpy() / 10
    missing = (y < 5) & (x > 10) & (x < 390) & (location["driver_number"].to_numpy() > 2)
    with pytest.raises(ValueError, match="off the outline"):
        build_outline(with_pit_lane(location.filter(pa.array(~missing)), 200), *track, IDENTITY, session_key=9473)


def test_an_outline_with_no_racing_positions_to_check_is_refused(track):
    line, segments = track
    field, _ = drive(line, drivers=list(range(1, 9)), laps=2, rate_hz=50.0)
    first = pc.min(field["date"]).as_py()
    slowed = [first + 2.5 * (d - first) for d in field["date"].to_pylist()]  # 20 m/s all the way round
    field = field.set_column(field.schema.get_field_index("date"), "date", pa.array(slowed, field["date"].type))
    with pytest.raises(ValueError, match="too few positions at racing speed"):
        build_outline(field, line, segments, IDENTITY, session_key=9473)


def test_moving_samples_drop_held_positions_and_keep_slow_corners():
    t = np.arange(12) * 0.25
    x = 100 + np.r_[np.arange(6) * 4.0, [20.0] * 3, 70.0, 74.0, 78.0]  # 16 m/s, then held, then a jump
    y = np.zeros(12)
    moving = moving_samples(t, x, y)
    assert moving[1:5].all()  # 16 m/s: a slow corner, under racing_samples' cut
    assert not moving[5:10].any()  # held, and either side of the hold and jump


def test_fallback_is_multiviewer_under_the_method(track):
    line, segments = track
    new_line, new_segments = fallback_tables(line, segments)
    assert set(new_line["method"].to_pylist()) == {METHOD} == set(new_segments["method"].to_pylist())
    assert new_line["x_m"].to_pylist() == line["x_m"].to_pylist()
    assert new_segments["start_m"].to_pylist() == segments["start_m"].to_pylist()
    assert layout_id(new_line) != layout_id(line)  # its alignments start afresh


def test_choose_outline_prefers_own_season_then_nearest_earlier():
    outlines = [
        {"circuit_key": 49, "layout_id": "a", "year": 2024, "session_key": 9673},
        {"circuit_key": 49, "layout_id": "a", "year": 2024, "session_key": 9600},
        {"circuit_key": 49, "layout_id": "a", "year": 2026, "session_key": 11000},
        {"circuit_key": 49, "layout_id": "b", "year": 2025, "session_key": 9998},
        {"circuit_key": 63, "layout_id": "a", "year": 2025, "session_key": 9999},
    ]
    assert choose_outline(outlines, 49, "a", 2024)["session_key"] == 9600
    assert choose_outline(outlines, 49, "a", 2025)["year"] == 2024  # tie: earlier
    assert choose_outline(outlines, 49, "a", 2027)["year"] == 2026
    assert choose_outline(outlines, 49, "a", 2023)["year"] == 2024
    assert choose_outline(outlines, 49, "a", None)["year"] == 2026
    assert choose_outline(outlines, 49, "c", 2024) is None


def test_build_sessions_takes_each_seasons_first_race_per_layout():
    races = [
        {"session_key": 3, "meeting_key": 30, "year": 2024, "circuit_key": 63, "layout_id": "a", "date_start": "2024-11-01"},
        {"session_key": 1, "meeting_key": 10, "year": 2024, "circuit_key": 63, "layout_id": "a", "date_start": "2024-03-02"},
        {"session_key": 2, "meeting_key": 20, "year": 2025, "circuit_key": 63, "layout_id": "a", "date_start": "2025-04-13"},
        {"session_key": 4, "meeting_key": 40, "year": 2024, "circuit_key": 49, "layout_id": "b", "date_start": "2024-04-21"},
    ]
    # The weekend's other sessions come before another meeting's race; a meeting with no race builds nothing.
    others = [
        {"session_key": 11, "meeting_key": 10, "year": 2024, "circuit_key": 63, "layout_id": "a", "date_start": "2024-02-29"},
        {"session_key": 12, "meeting_key": 10, "year": 2024, "circuit_key": 63, "layout_id": "a", "date_start": "2024-03-01"},
        {"session_key": 51, "meeting_key": 50, "year": 2024, "circuit_key": 63, "layout_id": "a", "date_start": "2024-02-21"},
    ]
    builds = build_sessions(races, others)
    assert [r["session_key"] for r in builds] == [1, 2, 4]
    assert [r["fallback_session_keys"] for r in builds] == [[12, 11, 3], [], []]
