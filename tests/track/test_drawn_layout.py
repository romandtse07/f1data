from datetime import timedelta

import numpy as np
import pytest
from test_track_crossings import SPEED, START, drive, stadium_row

from f1data.multiviewer.track_layout import layout_table
from f1data.track.drawn_layout import (
    DRAWN_SOURCE,
    corners_for,
    drawn_corners,
    drawn_layout,
    seed_lap,
    with_drawn,
)
from f1data.track.segments import centerline_table, segments_table

DRIVERS = list(range(1, 9))
# The stadium's two bends, as a hand-kept corner list would place them (metres, OpenF1's frame).
CORNERS = [
    {"layout_year": 2026, "corner_number": 1, "corner_letter": None, "x_m": 460.0, "y_m": 60.0, "source": "test"},
    {"layout_year": 2026, "corner_number": 2, "corner_letter": None, "x_m": -60.0, "y_m": 60.0, "source": "test"},
]


@pytest.fixture(scope="module")
def race():
    """A race round the stadium, dense enough to draw from, and its laps (each car's line passes)."""
    line = centerline_table(stadium_row())
    location, _ = drive(line, drivers=DRIVERS, laps=3, rate_hz=50.0)
    length = float(line["lap_length_m"][0].as_py())
    laps = []
    for k, driver in enumerate(DRIVERS):
        for n in range(1, 3):  # drive() puts car k at s = SPEED * t - 30 k
            start = START + timedelta(seconds=(n * length + 30 * k) / SPEED)
            laps.append({"driver_number": driver, "lap_number": n + 1, "date_start": start.isoformat(),
                         "lap_duration": length / SPEED, "is_pit_out_lap": False})
    return location, laps, line


@pytest.fixture(scope="module")
def layout(race):
    location, laps, _ = race
    return drawn_layout(location, laps, CORNERS, session_key=11369, circuit_key=153)


def test_the_seed_is_one_lap_from_the_line(race):
    location, laps, line = race
    x, y = seed_lap(location, laps)
    length = float(line["lap_length_m"][0].as_py())
    assert np.hypot(np.diff(x), np.diff(y)).sum() == pytest.approx(length, rel=0.02)
    assert np.hypot(x[0], y[0]) < 2  # the stadium's line is at the origin


def test_the_drawn_layout_is_multiviewer_shaped_and_says_so(layout, race):
    _, _, line = race
    assert layout["source"] == DRAWN_SOURCE and layout["sessionKey"] == 11369
    assert layout["year"] == 2026 and layout["circuitKey"] == 153
    assert [c["number"] for c in layout["corners"]] == [1, 2]
    assert layout["corners"][0]["trackPosition"] == {"x": 4600, "y": 600}
    # Every metre of the lap, starting at the line, on the track driven.
    x, y = np.array(layout["x"]) / 10, np.array(layout["y"]) / 10
    length = float(line["lap_length_m"][0].as_py())
    assert len(x) == pytest.approx(length, rel=0.02)
    assert np.hypot(x[0], y[0]) < 2
    cx, cy = line["x_m"].to_numpy(), line["y_m"].to_numpy()
    assert np.median(np.min(np.hypot(x[:, None] - cx[None, ::2], y[:, None] - cy[None, ::2]), axis=1)) < 1.0


def test_it_splits_like_any_layout(layout):
    row = layout_table({"meeting_key": 1294, "circuit_key": 153}, layout).to_pylist()[0]
    assert row["layout_year"] == 2026 and row["circuit_key"] == 153
    segments = segments_table(row)
    corners = [r["label"] for r in segments.to_pylist() if r["kind"] == "corner"]
    # The stadium's line is where T2 ends, so T2 is cut in two there (track_segments, step 5).
    assert sorted(set(corners)) == ["T1", "T2"]


def test_a_corner_off_the_line_is_refused(race):
    location, laps, _ = race
    off = [*CORNERS[:1], {**CORNERS[1], "x_m": -100.0}]
    with pytest.raises(ValueError, match=r"T2 is \d+ m off"):
        drawn_layout(location, laps, off, session_key=11369, circuit_key=153)


def test_no_clean_lap_is_no_seed(race):
    location, laps, _ = race
    with pytest.raises(ValueError, match="no clean laps"):
        seed_lap(location, [{**l, "is_pit_out_lap": True} for l in laps])


def test_the_kept_corners_load():
    madring = drawn_corners()[153]
    assert {c["layout_year"] for c in madring} == {2026}
    labels = [f"{c['corner_number']}{c['corner_letter'] or ''}" for c in madring]
    assert len(labels) == len(set(labels)) == 24 and "5A" in labels and "20A" in labels


def test_corners_for_picks_the_layout_year_in_force():
    corners = [{"layout_year": y, "corner_number": 1} for y in (2026, 2028)]
    assert [c["layout_year"] for c in corners_for(corners, 2027)] == [2026]
    assert [c["layout_year"] for c in corners_for(corners, 2028)] == [2028]
    assert [c["layout_year"] for c in corners_for(corners, 2025)] == [2026]


def test_multiviewers_layout_wins_over_a_drawn_one():
    ours, theirs = {"meeting_key": 1, "payload": "drawn"}, {"meeting_key": 1, "payload": "MultiViewer"}
    other = {"meeting_key": 2, "payload": "drawn"}
    assert with_drawn([theirs], [ours, other]) == [theirs, other]
