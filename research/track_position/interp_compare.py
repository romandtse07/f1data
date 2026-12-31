"""Lap times from line crossings vs OpenF1 lap_duration, per way of timing the crossing.

    python research/track_position/interp_compare.py DATA_DIR SESSION_KEY [WINDOW_S]

linear, pchip, spline and hermite (car_data speed as slope) interpolate between samples.
localquad fits a quadratic to the samples within ±WINDOW_S; speedfit fits integrated
car_data speed to them (scale and shift). WINDOW_S defaults to 3.
"""
import sys

import numpy as np
from common import Session, iso_secs, runs
from scipy.interpolate import CubicHermiteSpline, CubicSpline, PchipInterpolator
from scipy.optimize import brentq

METHODS = ["linear", "pchip", "spline", "hermite", "localquad", "speedfit"]


def crossings(tt, dist, tc, vc, wheel, lap_length, window):
    """Times the car crosses s = 0 in one run, per method."""
    vv = np.interp(tt, tc, vc)
    curves = {"pchip": PchipInterpolator(tt, dist), "spline": CubicSpline(tt, dist),
              "hermite": CubicHermiteSpline(tt, dist, vv)}
    out = {m: [] for m in METHODS}
    for n in range(int(np.ceil(dist[0] / lap_length)), int(np.floor(dist[-1] / lap_length)) + 1):
        target = n * lap_length
        k = np.searchsorted(dist, target)
        if k == 0 or k >= len(dist) or tt[k] - tt[k - 1] > 2:
            continue
        a, b = tt[k - 1], tt[k]
        lin = a + (b - a) * (target - dist[k - 1]) / (dist[k] - dist[k - 1])
        out["linear"].append(lin)
        for m, f in curves.items():
            out[m].append(brentq(lambda x, f=f, target=target: f(x) - target, a, b))
        w = np.abs(tt - lin) <= window
        roots = np.roots(np.polyfit(tt[w] - lin, dist[w] - target, 2))
        roots = roots[np.isreal(roots)].real
        roots = roots[np.abs(roots) < 1]
        out["localquad"].append(lin + (roots[np.argmin(np.abs(roots))] if len(roots) else 0.0))
        iw = np.interp(tt[w], tc, wheel)
        (scale, shift), *_ = np.linalg.lstsq(np.c_[iw - iw.mean(), np.ones(w.sum())], dist[w] - target, rcond=None)
        mean = iw.mean()
        fitted = lambda x, a=scale, b=shift, m=mean: a * (np.interp(x, tc, wheel) - m) + b
        try:
            out["speedfit"].append(brentq(fitted, lin - 1, lin + 1))
        except ValueError:
            out["speedfit"].append(lin)
    return out


def main(data_dir: str, session_key: str, window: str = "3") -> None:
    sess = Session(data_dir, int(session_key))
    window = float(window)
    errs = {m: [] for m in METHODS}
    for drv, t, s, _, _ in sess.matched():
        tc, vc = sess.wheel_speed(drv)
        wheel = np.r_[0, np.cumsum((vc[1:] + vc[:-1]) / 2 * np.diff(tc))]  # trapezoid
        cr = {m: [] for m in METHODS}
        for idx, dist in runs(t, s, sess.lap_length):
            for m, v in crossings(t[idx], dist, tc, vc, wheel, sess.lap_length, window).items():
                cr[m] += v
        cr = {m: np.array(v) for m, v in cr.items()}
        if not len(cr["linear"]):
            continue
        for lap in sess.clean_laps():
            if lap["driver_number"] != drv or not lap.get("lap_duration"):
                continue
            k = np.argmin(np.abs(cr["linear"] - iso_secs(lap["date_start"])))
            if abs(cr["linear"][k] - iso_secs(lap["date_start"])) > 1 or k + 1 >= len(cr["linear"]):
                continue
            # A crossing missing in between would make this two laps.
            if abs(cr["linear"][k + 1] - cr["linear"][k] - lap["lap_duration"]) > 2:
                continue
            for m in METHODS:
                errs[m].append(cr[m][k + 1] - cr[m][k] - lap["lap_duration"])
    print(f"session {session_key}: {len(errs['linear'])} laps, window +/-{window:g} s; "
          "lap time from crossings minus lap_duration, ms")
    print(f"{'method':10} {'median':>7} {'MAE':>6} {'p95':>6} {'max':>6}")
    for m in METHODS:
        e = np.array(errs[m]) * 1000
        print(f"{m:10} {np.median(e):7.1f} {np.mean(np.abs(e)):6.1f} "
              f"{np.percentile(np.abs(e), 95):6.1f} {np.abs(e).max():6.1f}")


if __name__ == "__main__":
    main(*sys.argv[1:])
