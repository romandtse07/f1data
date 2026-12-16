from datetime import UTC, datetime, timedelta

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc
import pytest

from f1data.multiviewer.track_crossings import CROSSINGS_SCHEMA, session_crossings
from f1data.multiviewer.track_segments import centerline_table, segments_table

START = datetime(2024, 3, 2, 15, 0, tzinfo=UTC)
SPEED = 50.0  # m/s


def stadium_row(straight=400.0, radius=60.0, step=5.0):
    """A track_layout row (decimetres): two straights, two numbered semicircles, anticlockwise."""
    pts = [(i * step, 0.0) for i in range(int(straight / step))]
    pts += [(straight + radius * np.cos(a), radius + radius * np.sin(a))
            for a in np.arange(-np.pi / 2, np.pi / 2, step / radius)]
    pts += [(straight - i * step, 2 * radius) for i in range(int(straight / step))]
    pts += [(radius * np.cos(a), radius + radius * np.sin(a))
            for a in np.arange(np.pi / 2, 3 * np.pi / 2, step / radius)]
    corners = [
        {"number": 1, "trackPosition": {"x": (straight + radius) * 10, "y": radius * 10}},
        {"number": 2, "trackPosition": {"x": -radius * 10, "y": radius * 10}},
    ]
    layout = {"x": [round(p[0] * 10) for p in pts], "y": [round(p[1] * 10) for p in pts], "corners": corners}
    return {"meeting_key": 1229, "circuit_key": 63, "layout_year": 2023, "payload": layout}


def drive(line, drivers, laps=3, rate_hz=4.0, seed=0):
    """location and car_data tables: each driver laps at SPEED, the later ones a few seconds behind."""
    rng = np.random.default_rng(seed)
    length = float(line["lap_length_m"][0].as_py())
    cs, cx, cy = (line[c].to_numpy() for c in ("s_m", "x_m", "y_m"))
    closed = np.r_[cs, length]
    loc, car = [], []
    for k, driver in enumerate(drivers):
        t = np.arange(0, laps * length / SPEED, 1 / rate_hz) + rng.uniform(0, 0.1)
        s = (SPEED * t - 30 * k) % length
        x = np.interp(s, closed, np.r_[cx, cx[0]])
        y = np.interp(s, closed, np.r_[cy, cy[0]])
        loc += [{"date": START + timedelta(seconds=float(ti)), "driver_number": driver,
                 "x": round(xi * 10), "y": round(yi * 10)} for ti, xi, yi in zip(t, x, y)]
        car += [{"date": START + timedelta(seconds=float(ti) + 0.05), "driver_number": driver,
                 "speed": round(SPEED * 3.6)} for ti in t]
    schema_loc = pa.schema([("date", pa.timestamp("us", tz="UTC")), ("driver_number", pa.int16()),
                            ("x", pa.int32()), ("y", pa.int32())])
    schema_car = pa.schema([("date", pa.timestamp("us", tz="UTC")), ("driver_number", pa.int16()),
                            ("speed", pa.int16())])
    return pa.Table.from_pylist(loc, schema=schema_loc), pa.Table.from_pylist(car, schema=schema_car)


@pytest.fixture(scope="module")
def track():
    row = stadium_row()
    return centerline_table(row), segments_table(row)


def crossings(track, location, car_data):
    line, segments = track
    return session_crossings(location, car_data, line, segments, session_key=9472, meeting_key=1229)


def test_every_driver_passes_every_boundary_each_lap(track):
    line, segments = track
    location, car_data = drive(line, [1, 44])
    out = crossings(track, location, car_data)
    assert out.schema == CROSSINGS_SCHEMA
    assert set(out["driver_number"].to_pylist()) == {1, 44}
    assert set(out["segment"].to_pylist()) == set(segments["segment"].to_pylist())
    starts = dict(zip(segments["segment"].to_pylist(), segments["start_m"].to_pylist()))
    assert all(starts[g] == pytest.approx(a) for g, a in zip(out["segment"].to_pylist(), out["at_m"].to_pylist()))
    assert set(out["method"].to_pylist()) == {segments["method"][0].as_py()}
    assert set(out["layout_year"].to_pylist()) == {2023}
    assert set(out["session_key"].to_pylist()) == {9472}
    # About laps x segments passes each (the first and last laps may miss one at the ends).
    n_segments = segments.num_rows
    for driver in (1, 44):
        n = out.filter(pc.equal(out["driver_number"], driver)).num_rows
        assert 2 * n_segments <= n <= 3 * n_segments + 1


def test_times_match_constant_speed(track):
    line, _ = track
    location, car_data = drive(line, [1])
    out = crossings(track, location, car_data)
    linear = np.array([(d - START).total_seconds() for d in out["linear"].to_pylist()])
    # The fit needs car_data either side, so the first and last passes may have none.
    fitted = out.filter(pc.is_valid(out["speed_fit"]))
    assert fitted.num_rows >= out.num_rows - 4
    fit = np.array([(d - START).total_seconds() for d in fitted["speed_fit"].to_pylist()])
    at = fitted["at_m"].to_numpy()
    length = float(line["lap_length_m"][0].as_py())
    # At constant speed a pass of at_m is at (n * length + at_m) / SPEED for some lap n.
    phase = (fit * SPEED - at) / length
    assert np.abs(phase - np.round(phase)).max() * length / SPEED < 0.05
    assert (np.diff(linear) > 0).all()


def test_no_car_data_gives_no_speed_fit(track):
    line, _ = track
    location, car_data = drive(line, [1, 44])
    out = crossings(track, location, car_data.filter(pc.equal(car_data["driver_number"], 1)))
    no_car = out.filter(pc.equal(out["driver_number"], 44))
    assert no_car.num_rows > 0
    assert no_car["speed_fit"].null_count == no_car.num_rows
    assert no_car["linear"].null_count == 0


def test_a_session_without_car_data(track):
    line, segments = track
    location, _ = drive(line, [1])
    out = session_crossings(location, None, line, segments, session_key=9472, meeting_key=1229)
    assert out.num_rows > 0
    assert out["speed_fit"].null_count == out.num_rows


def test_duplicate_and_unplaced_samples_dont_break_it(track):
    line, _ = track
    location, car_data = drive(line, [1])
    nulls = pa.table({"date": pa.array([START], location.schema.field("date").type),
                      "driver_number": pa.array([1], pa.int16()),
                      "x": pa.array([None], pa.int32()), "y": pa.array([None], pa.int32())})
    noisy = pa.concat_tables([location, location.slice(0, 50), nulls]).sort_by("date")
    assert crossings(track, noisy, car_data).equals(crossings(track, location, car_data))


def test_no_location_is_an_empty_table(track):
    line, _ = track
    location, car_data = drive(line, [1])
    out = crossings(track, location.slice(0, 0), car_data.slice(0, 0))
    assert out.num_rows == 0
    assert out.schema == CROSSINGS_SCHEMA


def test_centerline_and_segments_must_share_a_method(track):
    line, segments = track
    location, car_data = drive(line, [1])
    other = segments.set_column(segments.schema.get_field_index("method"), "method",
                                pa.array(["other"] * segments.num_rows))
    with pytest.raises(ValueError, match="method"):
        session_crossings(location, car_data, line, other, session_key=9472, meeting_key=1229)
