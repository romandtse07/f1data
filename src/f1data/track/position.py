"""Place car position samples on a track centerline: distance along the lap, and offset from the line.

    s, offset = match_to_centerline(t, x, y, cx, cy, cs, ch, lap_length)

One driver's samples from one session, in time order: t in seconds, x and y in metres
(OpenF1 location is decimetres: divide by 10). The centerline is a meeting's rows of
bronze.track__centerline in `point` order: x_m, y_m, s_m, heading_rad, and
lap_length_m. The result's s is on the same scale as track_segments' start_m and end_m.

Self-contained on purpose: numpy only, no f1data imports, so this file can run as is
in Airflow, a notebook, or as the body of a BigQuery Python UDF.

How:
1. Acquire: the nearest centerline point within MAX_OFFSET_M. Where two parts of the
   track are about as close (a figure-eight's crossover, a hairpin's two legs), the
   car's own direction of travel picks the part that runs the same way; without one,
   the sample waits.
2. Track: from the last match, predict where the car is now from its speed, and take
   the local minimum of distance nearest that prediction, within WINDOW_M of it. So a
   car follows the track through a crossover rather than jumping to the other part.
3. Project onto the centerline's tangent at that point, for s and a signed offset
   (positive to the left of the direction of travel) finer than the point spacing.
A sample with no position (NaN, or OpenF1's x = y = 0), further than MAX_OFFSET_M from
the line, or after a gap over MAX_GAP_S, isn't tracked from: the next one acquires again.
Unmatched samples get NaN for both.

Where the feed's frame differs from the centerline's, move the positions first:

    racing = racing_samples(t, x, y)                      # per car; the fit takes every car's
    alignment, (median, worst, on_track) = fit_alignment(x[racing], y[racing], cx, cy, cs, ch)
    x, y = apply_alignment(x, y, alignment)

Then when the car passes given distances (segment ends, sector lines):

    passes = crossing_times(t, s, offset, tc, speed, lap_length, at_m)

Each pass is timed three ways, to pick or blend downstream. Positions scatter 3-5 m,
so interpolating between them (linear) is off by ~45 ms. speed_fit fits car_data speed,
integrated over time, to the positions within ±FIT_WINDOW_S (a scale and a shift):
~15 ms when dry, worse when tyres slip. position_fit fits a quadratic to the positions
alone: ~20 ms dry, less affected by rain.

What the feed supports (snapped positions, timing accuracy, sector lines): research/track_position/position.md.
"""
import numpy as np

# A sample this far from the line isn't on the track; pit lanes are nearer than this.
MAX_OFFSET_M = 50.0
# How far from the prediction a car can be and still be tracked rather than acquired again.
WINDOW_M = 40.0
# Fastest an F1 car goes, with room to spare; caps the speed used to predict.
V_MAX_MPS = 100.0
# Longer than this without a sample, and the car could be anywhere: acquire again.
MAX_GAP_S = 5.0
# Points this far apart along the lap belong to different parts of the track.
BRANCH_M = 200.0
# Another part of the track within this much of the nearest makes the nearest ambiguous.
AMBIGUOUS_M = 15.0
# The car's direction must be within this of the line's to match a part of the track.
HEADING_TOL_RAD = np.radians(60.0)
# Under this movement between neighbouring samples, the car's direction is unknown.
MIN_MOVE_M = 2.0
# A tracked match further than this (on track it's under ~2 m) is checked against acquiring afresh.
RECHECK_M = 10.0

# Crossings: positions within this of the line count (the pit lane is further).
ON_TRACK_M = 5.0
# No crossing is timed across a gap in positions longer than this.
MAX_CROSSING_GAP_S = 2.0
# Half-width of the speed fit, and the fewest positions it needs.
FIT_WINDOW_S = 3.0
MIN_FIT_SAMPLES = 8
# A position this far behind the one before (or this far beyond what V_MAX_MPS allows)
# starts a new run; scatter alone is under this.
BACKWARD_M = 30.0
# Passes of one boundary closer than this are the same pass, seen from two runs.
SAME_PASS_S = 10.0

# Alignment: the feed's positions are snapped to a path of their own, which can sit in a
# different frame from the centerline (a shift and a slight rotation).
# A position counts for alignment when the car moves at least this fast on both sides of it:
# above any pit-lane limit, so the pit lane (a parallel path ~15 m off) and the garage don't.
RACING_MPS = 30.0
# Steps longer than this in time don't give a speed to trust.
RACING_STEP_S = 1.0
# Positions an alignment is measured and fitted on: an even subsample, and the fewest it needs.
ALIGN_SAMPLES = 4000
ALIGN_MIN_SAMPLES = 200
# The worst gap is the worst median over stretches of the lap this long with this many positions or more.
STRETCH_M = 200.0
STRETCH_MIN_SAMPLES = 20
# The fit keeps this fraction of positions nearest the line at each step, so stray ones don't pull it.
ALIGN_KEEP = 0.7
ALIGN_ITERATIONS = 40
# Iterating stops once a step moves the positions less than this.
ALIGN_CONVERGED_M = 0.001


def _wrap(d, period):
    """d folded into [-period / 2, period / 2)."""
    return (d + period / 2) % period - period / 2


def car_heading(t, x, y, valid):
    """Direction of travel at each sample from its neighbours, radians; NaN where unknown."""
    heading = np.full(len(t), np.nan)
    if len(t) < 2:
        return heading
    # Central difference where both neighbours are usable, one-sided at the ends and next to gaps.
    prev_ok = np.r_[False, valid[:-1] & valid[1:] & (np.diff(t) <= MAX_GAP_S)]
    next_ok = np.r_[valid[:-1] & valid[1:] & (np.diff(t) <= MAX_GAP_S), False]
    lo = np.where(prev_ok, np.arange(len(t)) - 1, np.arange(len(t)))
    hi = np.where(next_ok, np.arange(len(t)) + 1, np.arange(len(t)))
    dx, dy = x[hi] - x[lo], y[hi] - y[lo]
    moving = valid & (hi > lo) & (np.hypot(dx, dy) >= MIN_MOVE_M)
    heading[moving] = np.arctan2(dy[moving], dx[moving])
    return heading


def _acquire(px, py, heading, cx, cy, cs, ch, lap_length):
    """Index of the centerline point this sample is on, from scratch; None if far or ambiguous."""
    d = np.hypot(cx - px, cy - py)
    i = int(np.argmin(d))
    if d[i] > MAX_OFFSET_M:
        return None
    near = d < d[i] + AMBIGUOUS_M
    far = np.abs(_wrap(cs - cs[i], lap_length)) > BRANCH_M
    if not np.any(near & far):
        return i
    if np.isnan(heading):
        return None
    agrees = near & (np.abs(_wrap(ch - heading, 2 * np.pi)) <= HEADING_TOL_RAD)
    if not np.any(agrees):
        return None
    return int(np.flatnonzero(agrees)[np.argmin(d[agrees])])


def _track(px, py, predicted, half, cx, cy):
    """Index of the local minimum of distance nearest the predicted index; None if there's none in the window."""
    n = len(cx)
    idx = (predicted + np.arange(-half, half + 1)) % n
    d = np.hypot(cx[idx] - px, cy[idx] - py)
    # Interior minima only: one on the window's edge means the car is outside it.
    inner = d[1:-1]
    minima = np.flatnonzero((inner <= d[:-2]) & (inner <= d[2:])) + 1
    if not len(minima):
        return None
    # The minimum nearest the prediction, among those about as close as the closest:
    # a hairpin's other leg can be in the window, but it's further away.
    close = minima[d[minima] <= d[minima].min() + AMBIGUOUS_M]
    return int(idx[close[np.argmin(np.abs(close - half))]])


def match_to_centerline(t, x, y, cx, cy, cs, ch, lap_length):
    """Distance along the lap (s, metres in [0, lap_length)) and signed offset from the line (metres) per sample.

    t, x, y: one driver's samples in time order (seconds, metres). cx, cy, cs, ch: the
    centerline's points in order (metres, metres, metres along the lap, radians).
    Both outputs are NaN where a sample couldn't be placed.
    """
    t, x, y = (np.asarray(a, float) for a in (t, x, y))
    cx, cy, cs, ch = (np.asarray(a, float) for a in (cx, cy, cs, ch))
    lap_length = float(lap_length)
    if np.any(np.diff(t) < 0):
        raise ValueError("samples must be in time order")
    n = len(cx)
    spacing = lap_length / n
    half = max(2, int(np.ceil(WINDOW_M / spacing)))

    s_out = np.full(len(t), np.nan)
    offset_out = np.full(len(t), np.nan)
    valid = np.isfinite(x) & np.isfinite(y) & ~((x == 0) & (y == 0))
    heading = car_heading(t, x, y, valid)

    last = None  # (index, s, time) of the last placed sample, while tracking
    speed = 0.0
    for k in range(len(t)):
        if not valid[k]:
            last = None
            continue
        i = None
        if last is not None and t[k] - last[2] <= MAX_GAP_S:
            predicted = last[0] + round(speed * (t[k] - last[2]) / spacing)
            i = _track(x[k], y[k], predicted, half, cx, cy)
        else:
            last = None
        if i is None:
            last, speed = None, 0.0
            i = _acquire(x[k], y[k], heading[k], cx, cy, cs, ch, lap_length)
        elif np.hypot(x[k] - cx[i], y[k] - cy[i]) > RECHECK_M:
            # After a jump the window can hold the wrong stretch: take a nearer one if there is one.
            fresh = _acquire(x[k], y[k], heading[k], cx, cy, cs, ch, lap_length)
            if fresh is not None and np.hypot(x[k] - cx[fresh], y[k] - cy[fresh]) < np.hypot(x[k] - cx[i], y[k] - cy[i]):
                i, last, speed = fresh, None, 0.0
        if i is None:
            continue
        dx, dy = x[k] - cx[i], y[k] - cy[i]
        if np.hypot(dx, dy) > MAX_OFFSET_M:
            last = None
            continue
        cos_h, sin_h = np.cos(ch[i]), np.sin(ch[i])
        s = (cs[i] + dx * cos_h + dy * sin_h) % lap_length
        if s >= lap_length:  # float % can return the period itself
            s = 0.0
        s_out[k] = s
        offset_out[k] = -dx * sin_h + dy * cos_h
        if last is not None and t[k] > last[2]:
            speed = float(np.clip(_wrap(s - last[1], lap_length) / (t[k] - last[2]), 0.0, V_MAX_MPS))
        last = (i, s, t[k])
    return s_out, offset_out


def apply_alignment(x, y, alignment):
    """Positions moved into the centerline's frame: rotated about the origin by rotation_rad, then shifted.

    alignment: (dx_m, dy_m, rotation_rad); (0, 0, 0) leaves them as they are.
    """
    dx, dy, rot = alignment
    x, y = np.asarray(x, float), np.asarray(y, float)
    c, s = np.cos(rot), np.sin(rot)
    return c * x - s * y + dx, s * x + c * y + dy


def racing_samples(t, x, y):
    """Which of one car's samples (time order, metres) are at racing speed: the steps either side both are.

    Only these say where the track is: the pit lane, the garage, a stopped car and a
    position held unchanged between updates are all left out.
    """
    t, x, y = (np.asarray(a, float) for a in (t, x, y))
    if len(t) < 3:
        return np.zeros(len(t), bool)
    valid = np.isfinite(x) & np.isfinite(y) & ~((x == 0) & (y == 0))
    dt = np.diff(t)
    with np.errstate(divide="ignore", invalid="ignore"):
        v = np.hypot(np.diff(x), np.diff(y)) / dt
    fast = (dt > 0) & (dt <= RACING_STEP_S) & (v >= RACING_MPS) & (v <= V_MAX_MPS) & valid[1:] & valid[:-1]
    return np.r_[False, fast] & np.r_[fast, False]


def _align_points(x, y):
    """An even subsample (at most ALIGN_SAMPLES) of the positions, finite ones only."""
    x, y = np.asarray(x, float), np.asarray(y, float)
    ok = np.isfinite(x) & np.isfinite(y)
    x, y = x[ok], y[ok]
    step = max(1, int(np.ceil(len(x) / ALIGN_SAMPLES)))
    return x[::step], y[::step]


def _nearest(px, py, cx, cy):
    """Index of the nearest centerline point to each position (brute force, in chunks)."""
    out = np.empty(len(px), dtype=int)
    for lo in range(0, len(px), 256):
        d2 = (px[lo:lo + 256, None] - cx) ** 2 + (py[lo:lo + 256, None] - cy) ** 2
        out[lo:lo + 256] = np.argmin(d2, axis=1)
    return out


def _normal_offsets(px, py, cx, cy, ch):
    """Each position's signed distance from the centerline, across it at its nearest point; and the normals."""
    i = _nearest(px, py, cx, cy)
    nx, ny = -np.sin(ch[i]), np.cos(ch[i])
    return (px - cx[i]) * nx + (py - cy[i]) * ny, nx, ny


def alignment_gaps(x, y, cx, cy, cs, ch, alignment=(0.0, 0.0, 0.0)):
    """How far the positions sit from the centerline once aligned: (median m, worst stretch m, share on track).

    x, y: racing positions (racing_samples) of a session's cars, metres. The worst stretch
    is the largest median over STRETCH_M stretches of the lap, so a part of the track that
    doesn't match shows even when the rest does. In frame, a snapped feed sits ~0.1 m off
    (worst stretch under 1 m). The share on track is of positions within ON_TRACK_M, the ones
    crossing_times can use. All NaN with fewer than ALIGN_MIN_SAMPLES positions.
    """
    cx, cy, cs, ch = (np.asarray(a, float) for a in (cx, cy, cs, ch))
    px, py = _align_points(x, y)
    if len(px) < ALIGN_MIN_SAMPLES:
        return float("nan"), float("nan"), float("nan")
    px, py = apply_alignment(px, py, alignment)
    i = _nearest(px, py, cx, cy)
    off = np.abs((px - cx[i]) * -np.sin(ch[i]) + (py - cy[i]) * np.cos(ch[i]))
    stretch = (cs[i] // STRETCH_M).astype(int)
    medians = [np.median(off[stretch == k]) for k in np.unique(stretch) if np.sum(stretch == k) >= STRETCH_MIN_SAMPLES]
    worst = float(max(medians)) if medians else float("nan")
    return float(np.median(off)), worst, float(np.mean(off <= ON_TRACK_M))


def _fit_from(px, py, cx, cy, ch, alignment):
    """Point-to-line ICP from a starting alignment: the (dx, dy, rotation) minimising offsets across the line."""
    dx, dy, rot = alignment
    for _ in range(ALIGN_ITERATIONS):
        qx, qy = apply_alignment(px, py, (dx, dy, rot))
        off, nx, ny = _normal_offsets(qx, qy, cx, cy, ch)
        keep = np.abs(off) <= np.quantile(np.abs(off), ALIGN_KEEP)
        # A small extra rotation th and shift (tx, ty) about the origin, linearised: off + th n.(-qy, qx) + n.t = 0.
        a = np.c_[nx * -qy + ny * qx, nx, ny][keep]
        try:
            (th, tx, ty), *_ = np.linalg.lstsq(a, -off[keep], rcond=None)
        except np.linalg.LinAlgError:
            break
        c, s = np.cos(th), np.sin(th)
        dx, dy, rot = c * dx - s * dy + tx, s * dx + c * dy + ty, rot + th
        mx, my = apply_alignment(qx, qy, (tx, ty, th))
        if np.max(np.hypot(mx - qx, my - qy)) < ALIGN_CONVERGED_M:
            break
    return float(dx), float(dy), float(rot)


def fit_alignment(x, y, cx, cy, cs, ch):
    """The shift and rotation that put these positions on the centerline: ((dx_m, dy_m, rotation_rad), gaps).

    x, y: racing positions (racing_samples), metres. Started from no correction and from
    matching the centroids, the better of the two kept; gaps is alignment_gaps with it.
    ((0, 0, 0), (NaN, NaN)) with fewer than ALIGN_MIN_SAMPLES positions.
    """
    cx, cy, cs, ch = (np.asarray(a, float) for a in (cx, cy, cs, ch))
    px, py = _align_points(x, y)
    if len(px) < ALIGN_MIN_SAMPLES:
        return (0.0, 0.0, 0.0), (float("nan"),) * 3
    best = None
    for start in ((0.0, 0.0, 0.0), (cx.mean() - px.mean(), cy.mean() - py.mean(), 0.0)):
        found = _fit_from(px, py, cx, cy, ch, start)
        gaps = alignment_gaps(px, py, cx, cy, cs, ch, found)
        if best is None or gaps[0] < best[1][0]:
            best = (found, gaps)
    return best


def _runs(t, s, lap_length):
    """Stretches of samples to time crossings in, as (indices, unwrapped distance)."""
    step = _wrap(np.diff(s), lap_length)
    too_fast = step > V_MAX_MPS * np.diff(t) + BACKWARD_M  # a teleport, not driving
    breaks = (np.diff(t) > MAX_CROSSING_GAP_S) | (step < -BACKWARD_M) | too_fast
    for idx in np.split(np.arange(len(t)), np.flatnonzero(breaks) + 1):
        if len(idx) >= 2:
            dist = s[idx[0]] + np.r_[0, np.cumsum(step[idx[:-1]])]
            yield idx, np.maximum.accumulate(dist)


def _speed_fit_crossing(tt, dist, target, t_lin, tc, wheel):
    """When integrated wheel speed, fitted to the positions near t_lin, reaches target; None if it can't."""
    w = np.abs(tt - t_lin) <= FIT_WINDOW_S
    if w.sum() < MIN_FIT_SAMPLES or tc[0] > tt[w][0] or tc[-1] < tt[w][-1]:
        return None
    iw = np.interp(tt[w], tc, wheel)
    mean = iw.mean()
    try:
        (scale, shift), *_ = np.linalg.lstsq(np.c_[iw - mean, np.ones(len(iw))], dist[w] - target, rcond=None)
    except np.linalg.LinAlgError:
        return None
    if not scale > 0:
        return None
    # The fit is piecewise linear between car_data samples: find the piece it crosses zero in.
    lo, hi = t_lin - 1.0, t_lin + 1.0
    grid = np.r_[lo, tc[(tc > lo) & (tc < hi)], hi]
    val = scale * (np.interp(grid, tc, wheel) - mean) + shift
    up = np.flatnonzero((val[:-1] < 0) & (val[1:] >= 0))
    if not len(up):
        return None
    j = up[np.argmin(np.abs(grid[up] - t_lin))]
    return float(grid[j] + (grid[j + 1] - grid[j]) * -val[j] / (val[j + 1] - val[j]))


def _position_fit_crossing(tt, dist, target, t_lin):
    """When a quadratic fitted to the positions near t_lin reaches target; None if it can't."""
    w = np.abs(tt - t_lin) <= FIT_WINDOW_S
    if w.sum() < MIN_FIT_SAMPLES:
        return None
    try:
        roots = np.roots(np.polyfit(tt[w] - t_lin, dist[w] - target, 2))
    except np.linalg.LinAlgError:
        return None
    roots = roots[np.isreal(roots)].real
    roots = roots[np.abs(roots) <= 1.0]
    return float(t_lin + roots[np.argmin(np.abs(roots))]) if len(roots) else None


def crossing_times(t, s, offset, tc, speed, lap_length, at_m):
    """Every time the car passes one of the distances at_m, timed three ways.

    t, s, offset: one driver's matched samples (match_to_centerline), in time order.
    tc, speed: the same driver's car_data, seconds and m/s (car_data speed is km/h: / 3.6).
    at_m: distances along the lap to time, metres in [0, lap_length).
    Returns a dict of arrays, one entry per pass, in time order:
    - boundary: index into at_m
    - linear: interpolated between the two samples either side (always there)
    - speed_fit: integrated car_data speed fitted to the positions (best when dry)
    - position_fit: a quadratic fitted to the positions alone (no wheel slip, noisier)
    The fits are NaN where they can't be made. No pass is given across a gap in
    positions over MAX_CROSSING_GAP_S, or off the track.
    """
    t, s, offset = (np.asarray(a, float) for a in (t, s, offset))
    at_m = np.asarray(at_m, float)
    lap_length = float(lap_length)
    tc, speed = np.asarray(tc, float), np.asarray(speed, float)
    ok = np.isfinite(tc) & np.isfinite(speed)  # car_data speed can be null
    tc, first = np.unique(tc[ok], return_index=True)
    speed = speed[ok][first]
    wheel = np.r_[0, np.cumsum((speed[1:] + speed[:-1]) / 2 * np.diff(tc))]  # trapezoid

    keep = ~np.isnan(s) & (np.abs(offset) <= ON_TRACK_M)
    t, first = np.unique(t[keep], return_index=True)
    s = s[keep][first]

    found = []
    for idx, dist in _runs(t, s, lap_length):
        tt = t[idx]
        for b, at in enumerate(at_m):
            n0 = int(np.ceil((dist[0] - at) / lap_length))
            n1 = int(np.floor((dist[-1] - at) / lap_length))
            for n in range(n0, n1 + 1):
                target = n * lap_length + at
                k = np.searchsorted(dist, target)
                if k == 0 or k >= len(dist) or dist[k] == dist[k - 1]:
                    continue
                t_lin = tt[k - 1] + (tt[k] - tt[k - 1]) * (target - dist[k - 1]) / (dist[k] - dist[k - 1])
                by_speed = _speed_fit_crossing(tt, dist, target, t_lin, tc, wheel) if len(tc) > 1 else None
                by_position = _position_fit_crossing(tt, dist, target, t_lin)
                found.append((t_lin, b, np.nan if by_speed is None else by_speed,
                              np.nan if by_position is None else by_position))
    found.sort(key=lambda f: f[0])
    last, kept = {}, []
    for row in found:
        if row[0] - last.get(row[1], -np.inf) >= SAME_PASS_S:
            kept.append(row)
            last[row[1]] = row[0]
    return {
        "boundary": np.array([r[1] for r in kept], dtype=int),
        "linear": np.array([r[0] for r in kept], dtype=float),
        "speed_fit": np.array([r[2] for r in kept], dtype=float),
        "position_fit": np.array([r[3] for r in kept], dtype=float),
    }
