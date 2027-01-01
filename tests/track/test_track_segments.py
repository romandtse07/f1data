import itertools
import json
import math

import numpy as np
import pytest

from f1data.track.segments import (
    CENTERLINE_SCHEMA,
    CORNER,
    KINK,
    METHOD,
    MIN_STRAIGHT_M,
    SEGMENTS_SCHEMA,
    STRAIGHT,
    centerline_table,
    segments_table,
    track_segments,
)

STEP = 5.0  # metres between outline points, about MultiViewer's density


def trace(pieces):
    """A MultiViewer-style layout from ("S", length) and ("A", radius, degrees, corner?) pieces.

    Starts at the origin heading east. Arcs turn left for positive degrees. An arc marked
    as a corner gets a numbered corner at its middle, as MultiViewer places them.
    """
    x, y, h, s = 0.0, 0.0, 0.0, 0.0
    xs, ys, corners = [0.0], [0.0], []
    for piece in pieces:
        if piece[0] == "S":
            length = piece[1]
            steps = max(1, round(length / STEP))
            for _ in range(steps):
                x += math.cos(h) * length / steps
                y += math.sin(h) * length / steps
                s += length / steps
                xs.append(x)
                ys.append(y)
        else:
            _, radius, degrees, corner = piece
            sweep = math.radians(degrees)
            length = radius * abs(sweep)
            steps = max(2, round(length / STEP))
            for i in range(1, steps + 1):
                dh = sweep / steps
                x += math.cos(h + dh / 2) * length / steps
                y += math.sin(h + dh / 2) * length / steps
                h += dh
                s += length / steps
                xs.append(x)
                ys.append(y)
                if corner and i == steps // 2:
                    corners.append({"number": len(corners) + 1, "length": s * 10,
                                    "trackPosition": {"x": x * 10, "y": y * 10}})
    assert math.hypot(xs[-1], ys[-1]) < 1, "pieces don't close the loop"
    # MultiViewer's outline doesn't repeat its first point at the end.
    return {"x": [round(v * 10) for v in xs[:-1]], "y": [round(v * 10) for v in ys[:-1]], "corners": corners}


# 400 m straights joined by 50 m-radius semicircles, anticlockwise.
STADIUM = [("S", 200), ("A", 50, 180, True), ("S", 400), ("A", 50, 180, True), ("S", 200)]
STADIUM_LENGTH = 800 + 2 * math.pi * 50
# The stadium with a right-left chicane in each straight: corners T1, T2 adjacent.
JOG = [("A", 40, -45, True), ("A", 40, 45, True)]
CHICANES = [
    ("S", 75), *JOG, ("S", 150), ("A", 50, 180, True), ("S", 150), *JOG, ("S", 150), ("A", 50, 180, True), ("S", 75),
]


def assert_covers_lap(segments, length):
    assert segments[0].start_m == 0
    assert segments[-1].end_m == pytest.approx(length, rel=0.01)
    for a, b in itertools.pairwise(segments):
        assert a.end_m == pytest.approx(b.start_m)
        assert a.end_m > a.start_m


def test_stadium_has_two_corners_and_straights_between():
    segments = track_segments(trace(STADIUM))
    assert [g.kind for g in segments] == [STRAIGHT, CORNER, STRAIGHT, CORNER, STRAIGHT]
    assert [g.label for g in segments] == ["T2-T1", "T1", "T1-T2", "T2", "T2-T1"]
    assert_covers_lap(segments, STADIUM_LENGTH)
    for corner in segments[1], segments[3]:
        # Smoothing spreads a few degrees of each corner into the straights either side.
        assert corner.turn_deg == pytest.approx(180, abs=8)
        assert corner.direction == "left"
        assert corner.min_radius_m == pytest.approx(50, rel=0.15)
        # The arc is 157 m; smoothing blurs each end by a dozen metres.
        assert corner.end_m - corner.start_m == pytest.approx(math.pi * 50, abs=30)
        assert corner.start_m < corner.apex_m < corner.end_m
    assert segments[1].corner_number == 1 and segments[1].corner_letter is None
    assert segments[0].apex_m is None and segments[0].direction is None


def test_corner_starts_where_its_arc_does():
    t1 = track_segments(trace(STADIUM))[1]
    assert t1.start_m == pytest.approx(200, abs=15)
    assert t1.end_m == pytest.approx(200 + math.pi * 50, abs=15)


def test_clockwise_corners_turn_right():
    mirrored = [(p[0], p[1], -p[2], p[3]) if p[0] == "A" else p for p in STADIUM]
    corners = [g for g in track_segments(trace(mirrored)) if g.kind == CORNER]
    assert [g.direction for g in corners] == ["right", "right"]
    assert all(g.turn_deg == pytest.approx(-180, abs=8) for g in corners)


def test_chicane_corners_meet_without_a_straight():
    segments = track_segments(trace(CHICANES))
    assert_covers_lap(segments, 600 + 2 * math.pi * 50 + 4 * math.pi * 40 / 4)
    labels = [g.label for g in segments]
    assert labels == ["T6-T1", "T1", "T2", "T2-T3", "T3", "T3-T4", "T4", "T5", "T5-T6", "T6", "T6-T1"]
    t1, t2 = segments[1], segments[2]
    assert (t1.direction, t2.direction) == ("right", "left")
    assert t1.end_m == t2.start_m


def stadium_with(pieces):
    """The stadium with these pieces in the middle of both straights, so it still closes; numbered corners are T1, T2... in order."""
    half = [*pieces, ("S", 200), ("A", 50, 180, True)]
    return trace([("S", 100), *half, ("S", 200), *half, ("S", 100)])


def move_label(layout, number, metres):
    """Puts a corner's point this far along the outline from where it was."""
    x, y = np.array(layout["x"]), np.array(layout["y"])
    s = np.r_[0, np.cumsum(np.hypot(np.diff(x), np.diff(y)))]
    corner = next(c for c in layout["corners"] if c["number"] == number)
    corner["length"] += metres * 10
    corner["trackPosition"] = {"x": float(np.interp(corner["length"], s, x)), "y": float(np.interp(corner["length"], s, y))}


def test_a_corner_stays_in_the_bend_its_label_is_in():
    # Spa's Eau Rouge: a gentle left running into a tighter right, both labels late in their bends, so the
    # right's tightest place is nearer the left's label.
    layout = stadium_with([("A", 130, 22, True), ("A", 60, -30, True), ("A", 130, -14, False), ("A", 130, 22, True)])
    move_label(layout, 1, 12)
    move_label(layout, 2, 45)
    corners = [g for g in track_segments(layout) if g.kind == CORNER]
    assert [g.direction for g in corners[:3]] == ["left", "right", "left"]
    # Smoothing takes some of a bend that runs straight into the opposite one.
    assert corners[1].turn_deg < -30 and all(10 < g.turn_deg < 22 for g in (corners[0], corners[2]))


def test_a_label_just_past_a_big_bend_nobody_has_is_that_bends():
    # Monaco's harbour chicane: T2's label is on the flick out of it.
    layout = stadium_with([("A", 60, 45, True), ("A", 60, -57, False), ("A", 90, 12, True)])
    t1, t2 = [g for g in track_segments(layout) if g.kind == CORNER][:2]
    assert (t1.direction, t2.direction) == ("left", "right")
    assert t2.turn_deg < -40


def test_a_label_further_from_a_big_bend_keeps_its_own():
    layout = stadium_with([("A", 60, 45, True), ("A", 60, -57, False), ("S", 50), ("A", 90, 12, True)])
    t2 = [g for g in track_segments(layout) if g.kind == CORNER][1]
    assert t2.direction == "left" and t2.turn_deg < 15


def test_a_label_by_a_big_bend_with_its_own_number_keeps_its_own():
    layout = stadium_with([("A", 60, 45, True), ("A", 60, -57, True), ("A", 90, 12, True)])
    assert [g.direction for g in track_segments(layout) if g.kind == CORNER][:3] == ["left", "right", "left"]


def test_two_labels_by_one_big_bend_do_not_share_it():
    layout = stadium_with([("A", 100, -12, True), ("A", 25, 50, False), ("A", 100, -12, True), ("S", 100), ("A", 60, -26, False)])
    segments = track_segments(layout)
    assert all(a.end_m == b.start_m for a, b in zip(segments, segments[1:]))
    t1, t2 = [g for g in segments if g.kind == CORNER][:2]
    assert t1.direction != t2.direction


def test_a_label_beside_anothers_bend_is_not_cut_from_it():
    # Mexico City's T15: hardly a bend, between the exit of T14 and T16, which both turn the other way.
    layout = stadium_with([("A", 40, -45, True), ("S", 15), ("A", 400, 2, True), ("S", 15), ("A", 40, -60, True), ("A", 60, 103, False)])
    t1, t2, t3 = [g for g in track_segments(layout) if g.kind == CORNER][:3]
    assert t1.turn_deg < -40 and t3.turn_deg < -45
    assert abs(t2.turn_deg) < 6


def test_a_cut_does_not_depend_on_the_point_spacing(monkeypatch):
    # Between two rights, a slight left: it goes straight on either side of that, 40 m apart.
    layout = stadium_with([("A", 50, -50, True), ("A", 700, 2.8, False), ("S", 8), ("A", 50, -50, True), ("A", 50, 97.2, False)])
    cuts = []
    for step in np.arange(0.5, 1.5, 0.05):
        monkeypatch.setattr("f1data.track.segments.STEP_M", step)
        cuts.append(track_segments(layout)[1].end_m)
    assert np.ptp(cuts) < 5


def test_a_tight_corner_runs_on_through_the_wide_part_of_its_exit():
    layout = stadium_with([("A", 25, 60, True), ("A", 200, 14, False), ("S", 150), ("A", 50, -74, True)])
    segments = track_segments(layout)
    assert next(g for g in segments if g.label == "T1").turn_deg == pytest.approx(74, abs=3)
    assert abs(next(g for g in segments if g.label == "T1-T2").turn_deg) < 3


def test_an_unnumbered_bend_is_a_kink():
    layout = stadium_with([("A", 150, 25, False), ("S", 160), ("A", 150, -25, False)])
    segments = track_segments(layout)
    assert [g.label for g in segments if g.kind == KINK] == ["K2A", "K2B", "K1A", "K1B"]
    k2a, k2b = [g for g in segments if g.kind == KINK][:2]
    assert (k2a.direction, k2b.direction) == ("left", "right")
    assert k2a.corner_number is None and k2a.apex_m is not None
    assert [g.label for g in segments][:6] == ["T2-K2A", "K2A", "K2A-K2B", "K2B", "K2B-T1", "T1"]
    for g in segments:
        assert g.kind != STRAIGHT or abs(g.turn_deg) < 5


@pytest.mark.parametrize("gap, kinks", [(60, 1), (200, 0)])
def test_slight_bends_the_same_way_close_together_are_one_kink(gap, kinks):
    # Melbourne, round the lake: neither is a kink alone.
    layout = stadium_with([("A", 250, 11, False), ("S", gap), ("A", 250, 11, False), ("S", 200), ("A", 60, -22, True)])
    found = [g for g in track_segments(layout) if g.kind == KINK]
    assert len(found) == 2 * kinks  # one in each half of the lap
    assert all(g.turn_deg == pytest.approx(22, abs=2) for g in found)


def test_a_slight_bend_is_part_of_the_straight():
    segments = track_segments(stadium_with([("A", 300, 6, False), ("S", 100), ("A", 300, -6, False)]))
    assert {g.kind for g in segments} == {CORNER, STRAIGHT}


@pytest.mark.parametrize("gap, straights", [(80, 0), (160, 1)])
def test_a_short_gap_goes_to_the_corners_either_side(gap, straights):
    segments = track_segments(stadium_with([("A", 40, 45, True), ("S", gap), ("A", 40, -45, True)]))
    i, j = (next(i for i, g in enumerate(segments) if g.label == label) for label in ("T1", "T2"))
    assert j - i - 1 == straights
    # The lap's own start can still cut a straight short.
    assert all(g.end_m - g.start_m >= MIN_STRAIGHT_M for g in segments[1:-1] if g.kind == STRAIGHT)


def test_tail_past_the_start_is_dropped():
    layout = trace(STADIUM)
    # MultiViewer's lap often runs on past where it started.
    layout["x"] += [round(10 * d) for d in range(2, 30, 5)]
    layout["y"] += [0] * len(range(2, 30, 5))
    segments = track_segments(layout)
    assert_covers_lap(segments, STADIUM_LENGTH)
    assert sum(g.turn_deg for g in segments) == pytest.approx(360, abs=1)


def test_jitter_doesnt_change_the_result():
    layout = trace(STADIUM)
    rng = np.random.default_rng(0)
    jittery = {"x": [], "y": [], "corners": layout["corners"]}
    for x, y in zip(layout["x"], layout["y"]):
        jittery["x"] += [x, x + int(rng.integers(-3, 4))]
        jittery["y"] += [y, y + int(rng.integers(-3, 4))]
    plain, noisy = track_segments(layout), track_segments(jittery)
    assert [g.label for g in noisy] == [g.label for g in plain]
    for a, b in zip(plain, noisy):
        assert b.start_m == pytest.approx(a.start_m, abs=3)


def test_start_inside_a_corner_cuts_it_in_two():
    layout = trace(STADIUM)
    # Start the outline in the middle of the second semicircle, about 835 m in.
    x, y = np.array(layout["x"]), np.array(layout["y"])
    s = np.r_[0, np.cumsum(np.hypot(np.diff(x), np.diff(y)))]
    half = int(np.searchsorted(s, 8350))
    layout["x"] = layout["x"][half:] + layout["x"][:half]
    layout["y"] = layout["y"][half:] + layout["y"][:half]
    loop = s[-1] + math.hypot(x[-1] - x[0], y[-1] - y[0])
    for c in layout["corners"]:
        c["length"] = (c["length"] - s[half]) % loop
    segments = track_segments(layout)
    assert_covers_lap(segments, STADIUM_LENGTH)
    assert segments[0].label == segments[-1].label == "T2"
    assert sum(g.apex_m is not None for g in segments if g.label == "T2") == 1


def test_layout_without_corners_is_one_straight():
    layout = {**trace(STADIUM), "corners": []}
    segments = track_segments(layout)
    assert len(segments) == 1
    assert segments[0].kind == STRAIGHT
    assert_covers_lap(segments, STADIUM_LENGTH)


def test_same_layout_same_segments():
    layout = trace(CHICANES)
    assert track_segments(layout) == track_segments(json.loads(json.dumps(layout)))


def test_segments_table():
    row = {"meeting_key": 1229, "circuit_key": 63, "layout_year": 2022, "payload": json.dumps(trace(STADIUM))}
    table = segments_table(row)
    assert table.schema == SEGMENTS_SCHEMA
    rows = table.to_pylist()
    assert [r["segment"] for r in rows] == [1, 2, 3, 4, 5]
    assert {r["method"] for r in rows} == {METHOD}
    assert {r["meeting_key"] for r in rows} == {1229}
    assert all(r["lap_length_m"] == pytest.approx(rows[-1]["end_m"]) for r in rows)


def test_centerline_table_shares_the_segments_scale():
    row = {"meeting_key": 1229, "circuit_key": 63, "layout_year": 2022, "payload": json.dumps(trace(STADIUM))}
    points = centerline_table(row).to_pylist()
    segments = segments_table(row).to_pylist()
    assert centerline_table(row).schema == CENTERLINE_SCHEMA
    assert [p["point"] for p in points] == list(range(len(points)))
    assert points[0]["s_m"] == 0
    assert all(b["s_m"] > a["s_m"] for a, b in itertools.pairwise(points))
    assert points[0]["lap_length_m"] == pytest.approx(segments[-1]["end_m"])
    # T1's apex on the centerline is on the first semicircle: 50 m from its centre (200, 50).
    t1 = segments[1]
    apex = min(points, key=lambda p: abs(p["s_m"] - t1["apex_m"]))
    assert math.hypot(apex["x_m"] - 200, apex["y_m"] - 50) == pytest.approx(50, abs=3)
    # The lap starts heading east along the bottom straight, and the far straight runs west.
    assert points[0]["heading_rad"] == pytest.approx(0, abs=0.05)
    far = min(points, key=lambda p: math.hypot(p["x_m"] - 0, p["y_m"] - 100))
    assert abs(far["heading_rad"]) == pytest.approx(math.pi, abs=0.05)
