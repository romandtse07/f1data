from datetime import datetime, timedelta, timezone

import numpy as np
import pyarrow as pa
import pytest

from f1data.track.pit_lane import PIT_LANE_SCHEMA, build_pit_lane, visit_paths

T0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
HZ = 4
SPEED = 20.0
OFFSET = 15.0


def outline():
    """A 2 km straight along x, long enough for the lane; the way back is far off."""
    x = np.arange(0, 2000.0)
    x = np.r_[x, x[::-1]]
    n = len(x)
    y = np.r_[np.zeros(n // 2), np.full(n // 2, -500.0)]
    return pa.table({
        "circuit_key": [1] * n, "layout_year": [2026] * n, "layout_id": ["a"] * n, "point": np.arange(n),
        "s_m": np.arange(n, dtype=float), "x_m": x, "y_m": y, "heading_rad": np.r_[np.zeros(n // 2), np.full(n // 2, np.pi)],
    })


def visit(driver, *, jump_back=0.0, roll_back=0.0, frozen=False):
    """(location, visit): on the track to x = 600, on the lane 15 m left of it, back on the track from 1200."""
    x = np.arange(200 + driver * 0.7, 1800, SPEED / HZ)
    y = np.where((x >= 600) & (x < 1200), OFFSET, 0.0)
    if jump_back:
        # The feed carries it on along the track, then puts it on the lane further back.
        a = np.flatnonzero(x >= 600)[0]
        again = np.arange(x[a] - jump_back, x[a], SPEED / HZ)
        x, y = np.insert(x, a, again), np.insert(y, a, np.full(len(again), OFFSET))
    box = np.flatnonzero(x >= 900)[0]
    stand = x[box] - np.r_[np.zeros(4), np.linspace(0, roll_back, 4), np.full(4, roll_back)]
    x, y = np.insert(x, box + 1, stand), np.insert(y, box + 1, np.full(12, OFFSET))
    if frozen:
        inside = y > 0
        x[inside], y[inside] = 900.0, 400.0
    t = np.arange(len(x)) / HZ
    pits = np.flatnonzero(y > 0)
    at = lambda i: T0 + timedelta(seconds=float(t[i]))
    location = pa.table({
        "date": pa.array([at(i) for i in range(len(t))], pa.timestamp("us", tz="UTC")),
        "driver_number": [driver] * len(t), "x": x * 10, "y": y * 10,
    })
    return location, {"driver_number": driver, "lane_in": at(pits[0]), "lane_out": at(pits[-1])}


def race(n=8, **how):
    locations, visits = zip(*(visit(d, **how) for d in range(1, n + 1)))
    return pa.concat_tables(locations), list(visits)


def lane(location, visits):
    out = build_pit_lane(location, outline(), visits, session_key=7)
    assert out.schema.equals(PIT_LANE_SCHEMA)
    return out


def test_lane_runs_from_leaving_the_track_to_rejoining_it():
    out = lane(*race())
    assert out["entry_m"][0].as_py() == pytest.approx(600, abs=6)
    assert out["exit_m"][0].as_py() == pytest.approx(1200, abs=6)
    assert np.abs(out["offset_m"].to_numpy() - OFFSET).max() < 0.1
    assert out["visits"][0].as_py() == 8


@pytest.mark.parametrize("how", [{"jump_back": 30.0}, {"roll_back": 3.0}, {"jump_back": 30.0, "roll_back": 3.0}])
def test_lane_only_goes_forward(how):
    x = lane(*race(**how))["x_m"].to_numpy()
    assert np.diff(x).min() > 0


def test_positions_still_on_the_track_are_not_in_a_visit():
    location, visits = race(jump_back=30.0)
    for path in visit_paths(location, outline(), visits):
        assert (path[:, 1] == OFFSET).all()


def test_without_a_time_in():
    location, visits = race()
    out = lane(location, [{**v, "lane_in": None} for v in visits])
    assert out["entry_m"][0].as_py() == pytest.approx(600, abs=6)


def test_no_lane_from_cars_the_feed_froze_in_the_pits():
    with pytest.raises(ValueError, match="0 pit visits"):
        lane(*race(frozen=True))


def test_no_lane_from_a_few_visits():
    with pytest.raises(ValueError, match="4 pit visits"):
        lane(*race(4))
