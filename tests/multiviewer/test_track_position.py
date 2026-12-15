import math

import numpy as np
import pytest

from f1data.multiviewer.track_position import (
    MAX_OFFSET_M,
    crossing_times,
    match_to_centerline,
    udf_crossing_times,
)
from f1data.multiviewer.track_segments import centerline

RATE_HZ = 3.7  # about OpenF1 location's


def stadium(straight, radius, step=5.0):
    """A MultiViewer-style layout (decimetres): two straights and two semicircles, anticlockwise from the origin."""
    pts = []
    for i in range(int(straight / step)):
        pts.append((i * step, 0.0))
    for a in np.arange(-np.pi / 2, np.pi / 2, step / radius):
        pts.append((straight + radius * np.cos(a), radius + radius * np.sin(a)))
    for i in range(int(straight / step)):
        pts.append((straight - i * step, 2 * radius))
    for a in np.arange(np.pi / 2, 3 * np.pi / 2, step / radius):
        pts.append((radius * np.cos(a), radius + radius * np.sin(a)))
    return {"x": [round(p[0] * 10) for p in pts], "y": [round(p[1] * 10) for p in pts], "corners": []}


def figure_eight(size=400.0, points=600):
    """A lemniscate of Gerono: the track crosses itself at the origin, at right angles."""
    u = np.linspace(0, 2 * np.pi, points, endpoint=False)
    # Start away from the crossover, so the outline's first point is unambiguous.
    u = u + np.pi / 2
    x, y = size * np.sin(u), size * np.sin(u) * np.cos(u)
    return {"x": [round(v * 10) for v in x], "y": [round(v * 10) for v in y], "corners": []}


def columns(line):
    return line.x, line.y, line.s, line.heading, line.length_m


def drive(line, speed, laps, offset=0.0, noise=0.0, start_s=0.0, seed=0):
    """A car's samples going round `laps` times: t, x, y, and the true s. speed(s) in m/s."""
    rng = np.random.default_rng(seed)
    closed_s = np.r_[line.s, line.length_m]
    closed_x, closed_y = np.r_[line.x, line.x[0]], np.r_[line.y, line.y[0]]
    heading = np.unwrap(np.r_[line.heading, line.heading[0]])
    t, dist, ts, ss = 0.0, start_s, [], []
    while dist < start_s + laps * line.length_m:
        ts.append(t)
        ss.append(dist % line.length_m)
        # Sample interval jitters around the nominal rate, as OpenF1's does.
        dt = (1 / RATE_HZ) * rng.uniform(0.8, 1.2)
        dist += speed(dist % line.length_m) * dt
        t += dt
    s = np.array(ss)
    h = np.interp(s, closed_s, heading)
    x = np.interp(s, closed_s, closed_x) - offset * np.sin(h) + rng.normal(0, noise, len(s))
    y = np.interp(s, closed_s, closed_y) + offset * np.cos(h) + rng.normal(0, noise, len(s))
    return np.array(ts), x, y, s


def s_error(s, truth, length):
    return np.abs((s - truth + length / 2) % length - length / 2)


def assert_close(s, truth, length, noise):
    """Placed within the noise: along the track, position noise passes straight into s."""
    err = s_error(s, truth, length)
    assert np.median(err) < 0.2 + noise
    assert err.max() < 0.5 + 5 * noise


def varying(lo, hi, length):
    return lambda s: lo + (hi - lo) * (0.5 + 0.5 * math.sin(2 * math.pi * s / length * 3))


def test_follows_a_car_round_several_laps():
    line = centerline(stadium(400, 50))
    t, x, y, truth = drive(line, varying(20, 90, line.length_m), laps=3, offset=3.0, noise=0.5)
    s, offset = match_to_centerline(t, x, y, *columns(line))
    assert not np.isnan(s).any()
    assert_close(s, truth, line.length_m, 0.5)
    assert np.median(offset) == pytest.approx(3.0, abs=0.3)
    assert ((s >= 0) & (s < line.length_m)).all()


def test_keeps_to_its_leg_of_a_hairpin():
    # Legs 16 m apart, closer than the window: the car mustn't jump to the other one.
    line = centerline(stadium(300, 8))
    t, x, y, truth = drive(line, varying(15, 80, line.length_m), laps=2, offset=-2.0, noise=0.5)
    s, _ = match_to_centerline(t, x, y, *columns(line))
    assert not np.isnan(s).any()
    assert_close(s, truth, line.length_m, 0.5)


def test_follows_through_a_figure_eight_crossover():
    line = centerline(figure_eight())
    t, x, y, truth = drive(line, varying(30, 90, line.length_m), laps=2, noise=0.5)
    s, _ = match_to_centerline(t, x, y, *columns(line))
    assert not np.isnan(s).any()
    assert_close(s, truth, line.length_m, 0.5)


def test_acquires_on_the_crossover_by_direction():
    line = centerline(figure_eight())
    # Origin is the crossover; start the car just before it on each branch.
    at_cross = np.flatnonzero(np.hypot(line.x, line.y) < 3)
    branches = [at_cross[0], at_cross[np.argmax(np.abs(line.s[at_cross] - line.s[at_cross[0]]) > 100)]]
    for i in branches:
        t, x, y, truth = drive(line, lambda s: 60.0, laps=0.2, start_s=line.s[i] - 2)
        s, _ = match_to_centerline(t, x, y, *columns(line))
        assert s_error(s[0], truth[0], line.length_m) < 2.0


def test_a_stationary_car_on_the_crossover_waits_for_a_direction():
    line = centerline(figure_eight())
    s, _ = match_to_centerline([0, 1, 2], [0.0, 0.0, 0.5], [0.5, 0.5, 0.5], *columns(line))
    assert np.isnan(s).all()


def test_unplaceable_samples_are_nan_and_tracking_resumes():
    line = centerline(stadium(400, 50))
    t, x, y, truth = drive(line, lambda s: 60.0, laps=1)
    x, y = x.copy(), y.copy()
    x[10], y[10] = 0.0, 0.0                       # OpenF1's no-position
    x[20], y[20] = np.nan, np.nan
    x[30], y[30] = x[30] + 0, y[30] - 3 * MAX_OFFSET_M  # off the track
    s, _ = match_to_centerline(t, x, y, *columns(line))
    assert np.isnan(s[[10, 20, 30]]).all()
    others = np.setdiff1d(np.arange(len(t)), [10, 20, 30])
    assert not np.isnan(s[others]).any()
    assert s_error(s[others], truth[others], line.length_m).max() < 1.0


def test_acquires_again_after_a_gap():
    line = centerline(stadium(400, 50))
    t, x, y, truth = drive(line, lambda s: 70.0, laps=2)
    keep = (t < 5) | (t > 25)  # 20 s without samples: the car is a lap further on
    s, _ = match_to_centerline(t[keep], x[keep], y[keep], *columns(line))
    assert not np.isnan(s).any()
    assert s_error(s, truth[keep], line.length_m).max() < 1.0


def test_samples_out_of_order_are_refused():
    line = centerline(stadium(400, 50))
    with pytest.raises(ValueError):
        match_to_centerline([1.0, 0.0], [0.0, 10.0], [0.0, 0.0], *columns(line))


def simulate(length, speed, duration, pos_noise=4.0, seed=1):
    """A car's matched samples and car_data on separate jittered clocks, plus its true distance over time.

    Positions scatter pos_noise m along the track, as OpenF1's do; car_data speed is whole km/h.
    """
    rng = np.random.default_rng(seed)
    fine_t = np.arange(0, duration, 0.001)
    fine_d = np.r_[0, np.cumsum(speed(fine_t[:-1]) * 0.001)]

    def clock(interval):
        return np.cumsum(rng.uniform(0.8, 1.2, int(duration / interval)) * interval)

    t = clock(0.24)
    t = t[t < fine_t[-1]]
    s = (np.interp(t, fine_t, fine_d) + rng.normal(0, pos_noise, len(t))) % length
    tc = clock(0.27)
    tc = tc[tc < fine_t[-1]]
    v = np.round(speed(tc) * 3.6) / 3.6
    return t, s, np.zeros(len(t)), tc, v, (fine_t, fine_d)


def true_times(truth, length, at):
    fine_t, fine_d = truth
    passes = np.arange(np.ceil(fine_d[0] / length), np.floor(fine_d[-1] / length) + 1) * length + at
    return np.interp(passes, fine_d, fine_t)


def braking_lap(t):
    """Speed swinging 30-85 m/s over each ~20 s, like a lap's straights and corners."""
    return 57.5 + 27.5 * np.sin(2 * np.pi * t / 20)


def test_fits_beat_interpolating_noisy_positions():
    length = 1000.0
    t, s, off, tc, v, truth = simulate(length, braking_lap, 600)
    passes = crossing_times(t, s, off, tc, v, length, [300.0])
    assert (passes["boundary"] == 0).all()
    expected = true_times(truth, length, 300.0)
    assert len(passes["linear"]) == len(expected)
    err = {m: np.abs(passes[m] - expected) for m in ("linear", "speed_fit", "position_fit")}
    # 4 m of scatter at ~60 m/s is ~65 ms per sample; the fits average ~25 of them.
    assert np.median(err["speed_fit"]) < 0.02
    assert np.median(err["speed_fit"]) < np.median(err["linear"]) / 2
    assert np.median(err["position_fit"]) < np.median(err["linear"])


def test_without_car_data_only_the_speed_fit_is_missing():
    length = 1000.0
    t, s, off, _, _, _ = simulate(length, braking_lap, 120)
    passes = crossing_times(t, s, off, [], [], length, [300.0])
    assert len(passes["linear"]) > 0
    assert np.isnan(passes["speed_fit"]).all()
    assert not np.isnan(passes["position_fit"]).any()


def test_every_boundary_every_lap_in_time_order():
    length = 1000.0
    t, s, off, tc, v, truth = simulate(length, lambda t: np.full_like(t, 60.0), 120, pos_noise=1.0)
    at = [0.0, 250.0, 700.0]
    passes = crossing_times(t, s, off, tc, v, length, at)
    boundary, times = passes["boundary"], passes["speed_fit"]
    assert (np.diff(passes["linear"]) > 0).all()
    for b, a in enumerate(at):
        expected = true_times(truth, length, a)
        expected = expected[(expected > t[0]) & (expected < t[-1])]
        got = times[boundary == b]
        assert len(got) == len(expected)
        assert np.abs(got - expected).max() < 0.05


def test_no_crossing_across_a_gap_or_off_the_track():
    length = 1000.0
    t, s, off, tc, v, truth = simulate(length, lambda t: np.full_like(t, 50.0), 60, pos_noise=0.5)
    # The car passes 500 m at ~10 s, 30 s and 50 s: drop positions around the first, put the second in the pit lane.
    gap = (t > 8) & (t < 12)
    pit = (t > 28) & (t < 32)
    off = off.copy()
    off[pit] = -15.0
    times = crossing_times(t[~gap], s[~gap], off[~gap], tc, v, length, [500.0])["speed_fit"]
    assert len(times) == 1
    assert times[0] == pytest.approx(true_times(truth, length, 500.0)[2], abs=0.05)


def test_a_missing_speed_doesnt_break_the_session():
    length = 1000.0
    t, s, off, tc, v, truth = simulate(length, braking_lap, 120)
    v = v.copy()
    v[50] = np.nan  # car_data speed is nullable
    passes = crossing_times(t, s, off, tc, v, length, [300.0])
    assert not np.isnan(passes["speed_fit"]).all()
    expected = true_times(truth, length, 300.0)
    assert len(passes["speed_fit"]) == len(expected)


def test_a_teleport_isnt_timed_as_crossings():
    length = 1000.0
    t, s, off, tc, v, _ = simulate(length, lambda t: np.full_like(t, 50.0), 30, pos_noise=0.5)
    # Halfway, the feed jumps 400 m ahead in one sample (as at pit entry) and carries on from there.
    jump = len(t) // 2
    s = s.copy()
    s[jump:] = (s[jump:] + 400.0) % length
    jumped_over = (s[jump - 1] + 200.0) % length
    passes = crossing_times(t, s, off, tc, v, length, [jumped_over])
    assert not ((passes["linear"] > t[jump - 1]) & (passes["linear"] < t[jump])).any()


def test_a_jump_to_the_other_leg_is_followed():
    # Hairpin legs 16 m apart: a sample that jumps across sits inside the tracking window
    # on the old leg, 16 m off. It must go to the leg it's on.
    line = centerline(stadium(300, 8))
    t, x, y, truth = drive(line, lambda s: 40.0, laps=0.5)
    i = np.argmin(np.abs(truth - 100))  # on the bottom straight, 100 m in
    x, y = x.copy(), y.copy()
    x[i:], y[i:] = x[i], 16.0  # from here the feed puts the car on the top straight, standing still
    s, offset = match_to_centerline(t, x, y, *columns(line))
    top = (line.s > line.length_m / 2) & (np.abs(line.y - 16) < 1)
    assert np.abs(offset[i + 2:]).max() < 1.0
    assert line.s[top].min() <= s[i + 2] <= line.s[top].max()


def test_udf_matches_then_times_in_plain_values():
    line = centerline(stadium(400, 50))
    t, x, y, _ = drive(line, lambda s: 60.0, laps=3, noise=0.5)
    tc = np.arange(t[0], t[-1], 0.27)
    v = np.full(len(tc), 60.0)
    at = [0.0, 300.0]
    rows = udf_crossing_times(list(t), list(x), list(y), list(tc), list(v),
                              *(list(c) for c in columns(line)[:4]), line.length_m, at)
    s, offset = match_to_centerline(t, x, y, *columns(line))
    passes = crossing_times(t, s, offset, tc, v, line.length_m, at)
    assert len(rows) == len(passes["linear"]) >= 4
    assert [r["boundary"] for r in rows] == passes["boundary"].tolist()
    assert [r["at_m"] for r in rows] == [at[b] for b in passes["boundary"]]
    assert [r["speed_fit"] for r in rows] == pytest.approx(passes["speed_fit"].tolist())
    assert all(type(r["linear"]) is float and type(r["boundary"]) is int for r in rows)


def test_udf_gives_none_for_a_missing_fit_and_no_rows_for_no_data():
    line = centerline(stadium(400, 50))
    t, x, y, _ = drive(line, lambda s: 60.0, laps=2, noise=0.5)
    rows = udf_crossing_times(list(t), list(x), list(y), None, [], *columns(line), [0.0])
    assert rows and all(r["speed_fit"] is None for r in rows)
    assert udf_crossing_times(None, None, None, None, None, *columns(line), [0.0]) == []
