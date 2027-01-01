from datetime import datetime, timedelta, timezone

import numpy as np
import pyarrow as pa
import pytest

from f1data.track.alignment import layout_id
from f1data.track.pit_lane import (
    METHOD,
    MIN_VISITS,
    PIT_LANE_SCHEMA,
    build_pit_lane,
    lane_is_current,
    lane_metadata,
    lane_sessions,
    out_lap_visits,
    pit_visits,
    visit_paths,
)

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


def visit(driver, *, jump_back=0.0, roll_back=0.0, frozen=False, start=600, end=1200):
    """(location, visit): on the track to x = start, on the lane 15 m left of it, back on the track from end."""
    x = np.arange(200 + driver * 0.7, 1800, SPEED / HZ)
    y = np.where((x >= start) & (x < end), OFFSET, 0.0)
    if jump_back:
        # The feed carries it on along the track, then puts it on the lane further back.
        a = np.flatnonzero(x >= start)[0]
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


def test_lane_reaches_as_far_as_visits_go_whichever_it_is_drawn_from():
    """A third leave the track's line 100 m early: no ordinary visit shows that part, and it's more than one pass adds."""
    early = [visit(d, start=500, end=1100) for d in range(1, 4)]
    late = [visit(d) for d in range(4, 10)]
    locations, visits = zip(*early, *late)
    out = lane(pa.concat_tables(locations), list(visits))
    assert out["entry_m"][0].as_py() == pytest.approx(500, abs=8)
    assert out["exit_m"][0].as_py() == pytest.approx(1200, abs=8)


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


def test_pit_visits_from_openf1_records():
    got = pit_visits([
        {"driver_number": 43, "date": "2026-03-08T05:12:34.739000+00:00", "lane_duration": 18.5},
        {"driver_number": 1, "date": "2026-03-08T05:12:34+00:00", "lane_duration": None},
    ])
    out = datetime(2026, 3, 8, 5, 12, 34, 739000, tzinfo=timezone.utc)
    assert got[0] == {"driver_number": 43, "lane_out": out, "lane_in": out - timedelta(seconds=18.5)}
    assert got[1]["lane_in"] is None and got[1]["lane_out"] == out.replace(microsecond=0)


def test_out_laps_stand_in_for_pit_records():
    def lap(number, out, at=T0):
        return {"driver_number": 1, "lap_number": number, "is_pit_out_lap": out, "date_start": at and at.isoformat()}
    # The start, an ordinary lap and one without a time are no visits.
    assert len(out_lap_visits([lap(1, True), lap(2, False), lap(3, True), lap(4, None), lap(5, True, None)])) == 1
    location, visits = race()
    line = T0 + timedelta(seconds=45)  # the finish line halfway down the lane
    laps = [{**lap(3, True, line), "driver_number": v["driver_number"]} for v in visits]
    assert lane(location, out_lap_visits(laps))["entry_m"][0].as_py() == pytest.approx(600, abs=6)


def session(key, name="Race", *, meeting=1, year=2026, layout="a", visits=MIN_VISITS, day=None):
    return {"session_key": key, "meeting_key": meeting, "year": year, "layout_id": layout, "session_name": name,
            "date_start": f"{year}-06-{day or key:02}", "visits": visits}


def beside(key, meeting=1):
    return {"session_key": key, "meeting_key": meeting, "year": 2026, "layout_id": "a"}


def test_sessions_own_then_race_then_weekend_then_season():
    sessions = [
        session(1, "Practice 1"), session(2, "Practice 2"), session(3, "Qualifying"), session(4, "Race"),
        session(11, "Practice 1", meeting=2), session(12, "Race", meeting=2), session(22, "Race", meeting=3),
    ]
    assert lane_sessions(beside(3), sessions) == [3, 4, 2, 1, 12, 22, 11]
    assert lane_sessions(beside(4), sessions[::-1]) == [4, 3, 2, 1, 12, 22, 11]
    # An outline its weekend couldn't give comes from a later race: still that one first.
    assert lane_sessions(beside(12), sessions) == [12, 4, 3, 2, 1, 22, 11]


def test_sessions_never_another_season_or_layout_or_one_without_visits():
    sessions = [session(3, "Qualifying", visits=0), session(4, visits=MIN_VISITS - 1), session(12, meeting=2, year=2025),
                session(22, meeting=3, layout="b"), session(23, meeting=4, layout=None)]
    assert lane_sessions(beside(3), sessions) == []


def test_a_lane_is_current_until_what_it_was_drawn_with_changes():
    kept = lane_metadata("p", [3, 4])
    assert kept["session_key"] == "4" and kept["method"] == METHOD
    assert lane_is_current(kept, "p", [3, 4])
    assert lane_is_current(kept, "p", [3, 4, 2, 12])  # new sessions after the one that drew it
    assert not lane_is_current(None, "p", [3, 4])
    assert not lane_is_current({}, "p", [3, 4])
    assert not lane_is_current(kept, "q", [3, 4])
    assert not lane_is_current({**kept, "method": "older"}, "p", [3, 4])
    assert not lane_is_current(kept, "p", [5, 3, 4])  # one to try first
    assert not lane_is_current(kept, "p", [])


def test_no_lane_is_current_until_there_is_another_session():
    none = lane_metadata("p", [3, 4], drawn=False)
    assert none["session_key"] == ""
    assert lane_is_current(none, "p", [3, 4])
    assert not lane_is_current(none, "p", [3, 4, 5]) and not lane_is_current(none, "q", [3, 4])
    assert lane_is_current(lane_metadata("p", [], drawn=False), "p", [])
    assert not lane_is_current(lane_metadata("p", [], drawn=False), "p", [3])


def test_a_rebuilt_outline_is_noticed_by_its_points():
    before = outline().append_column("method", pa.array(["m"] * outline().num_rows))
    y = before["y_m"].to_numpy().copy()
    y[500:520] += 0.5
    after = before.set_column(before.schema.get_field_index("y_m"), "y_m", pa.array(y))
    # What the outline says of itself is the same; only its points aren't.
    assert before["layout_id"].equals(after["layout_id"])
    kept = lane_metadata(layout_id(before), [3])
    assert lane_is_current(kept, layout_id(before.take(pa.array(np.arange(before.num_rows)[::-1]))), [3])
    assert not lane_is_current(kept, layout_id(after), [3])
