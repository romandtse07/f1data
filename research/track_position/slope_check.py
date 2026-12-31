"""z noise, wheel vs map distance on slopes, and sector-line timing with and without slope correction.

    python research/track_position/slope_check.py DATA_DIR SESSION_KEY
"""
import sys

import numpy as np
from common import Session, iso_secs, runs
from scipy.optimize import brentq

WINDOW_S = 3.0
BIN_M = 10.0
SECTION_M = 250.0


def elevation(sess, drivers):
    """Per BIN_M of the lap: median z, its spread across cars, and the smoothed grade."""
    nb = int(np.ceil(sess.lap_length / BIN_M))
    b = np.concatenate([(s // BIN_M).astype(int) for _, s, _ in drivers.values()])
    z = np.concatenate([z for *_, z in drivers.values()])
    prof, mad = np.full(nb, np.nan), np.full(nb, np.nan)
    for i in range(nb):
        zi = z[b == i]
        if len(zi):
            prof[i] = np.median(zi)
            mad[i] = np.median(np.abs(zi - prof[i]))
    have = ~np.isnan(prof)
    prof = np.interp(np.arange(nb), np.flatnonzero(have), prof[have], period=nb)
    k = 6  # ~60 m smoothing
    smooth = np.convolve(np.r_[prof[-k:], prof, prof[:k]], np.ones(2 * k + 1) / (2 * k + 1), "valid")
    grade = (np.roll(smooth, -1) - np.roll(smooth, 1)) / (2 * BIN_M)
    return prof, mad, grade


def fit_at(tt, dist, tc, wheel, at):
    """Integrated wheel speed fitted to the positions within ±WINDOW_S of `at`; None if too few."""
    w = np.abs(tt - at) <= WINDOW_S
    if w.sum() < 8:
        return None
    iw = np.interp(tt[w], tc, wheel)
    (scale, shift), *_ = np.linalg.lstsq(np.c_[iw - iw.mean(), np.ones(w.sum())], dist[w], rcond=None)
    return lambda x: scale * (np.interp(x, tc, wheel) - iw.mean()) + shift


def main(data_dir: str, session_key: str) -> None:
    sess = Session(data_dir, int(session_key))
    L = sess.lap_length
    drivers = {drv: (t, s, z) for drv, t, s, z, _ in sess.matched()}
    prof, mad, grade = elevation(sess, drivers)
    factor = np.sqrt(1 + grade ** 2)  # road metres per map metre
    nb = len(factor)
    print(f"session {session_key}, lap {L:.0f} m")
    print(f"  z range {prof.min():.1f}..{prof.max():.1f} m; spread at a given s (MAD): "
          f"median {np.nanmedian(mad):.2f} m, p95 {np.nanpercentile(mad, 95):.2f} m")
    print(f"  max |grade| {np.abs(grade).max() * 100:.1f}%; road/map over the lap {factor.mean():.5f}")

    ns = int(L // SECTION_M)
    ratios = [[] for _ in range(ns)]
    fits = {}
    for drv, (t, s, _) in drivers.items():
        tc, vc = sess.wheel_speed(drv)
        fits[drv] = []
        for idx, dist in runs(t, s, L, min_samples=50):
            tt = t[idx]
            inr = (tc >= tt[0]) & (tc <= tt[-1])
            tci, vci = tc[inr], vc[inr]
            s_c = np.interp(tci, tt, dist) % L
            flat = np.r_[0, np.cumsum((vci[1:] + vci[:-1]) / 2 * np.diff(tci))]
            vmap = vci / factor[(s_c // BIN_M).astype(int) % nb]
            sloped = np.r_[0, np.cumsum((vmap[1:] + vmap[:-1]) / 2 * np.diff(tci))]
            fits[drv].append((tt, dist, tci, flat, sloped))
            for n in range(int(np.ceil(dist[0] / L)), int(dist[-1] // L)):
                edges = n * L + np.arange(ns + 1) * SECTION_M
                r = np.diff(np.interp(np.interp(edges, dist, tt), tci, flat)) / SECTION_M
                for i, x in enumerate(r / np.median(r)):
                    ratios[i].append(x)
    seen = np.array([np.median(r) for r in ratios])
    predicted = np.array([factor[int(i * SECTION_M / BIN_M):int((i + 1) * SECTION_M / BIN_M)].mean()
                          for i in range(ns)])
    predicted /= np.median(predicted)
    print(f"  wheel/map per {SECTION_M:.0f} m (normalised): seen {seen.min():.4f}..{seen.max():.4f}, "
          f"slope predicts {predicted.min():.4f}..{predicted.max():.4f}, "
          f"correlation {np.corrcoef(seen, predicted)[0, 1]:.2f}")

    # Sector lines: s at our line crossing + duration_sector_1, then + duration_sector_2.
    at_line = {"flat": {1: [], 2: []}, "slope": {1: [], 2: []}}
    speeds = {1: [], 2: []}
    for lap in sess.clean_laps():
        drv = lap["driver_number"]
        if drv not in fits or not (lap.get("duration_sector_1") and lap.get("duration_sector_2")):
            continue
        t0 = iso_secs(lap["date_start"])
        for tt, dist, tci, flat, sloped in fits[drv]:
            if not (tt[0] + WINDOW_S < t0 < tt[-1] - 60):
                continue
            for name, wheel in (("flat", flat), ("slope", sloped)):
                f0 = fit_at(tt, dist, tci, wheel, t0)
                if f0 is None:
                    break
                n = np.round(f0(t0) / L)
                try:
                    tl = brentq(lambda x, f0=f0, n=n: f0(x) - n * L, t0 - 1, t0 + 1)
                except ValueError:
                    break
                at = tl
                for sector in (1, 2):
                    at += lap[f"duration_sector_{sector}"]
                    f = fit_at(tt, dist, tci, wheel, at)
                    if f is None or at > tt[-1]:
                        break
                    at_line[name][sector].append(f(at) - n * L)
                    if name == "flat":
                        speeds[sector].append(np.interp(at, tci, np.gradient(flat, tci)))
            break
    for sector in (1, 2):
        v = np.median(speeds[sector])
        for name in ("flat", "slope"):
            x = np.array(at_line[name][sector])
            spread = 1.4826 * np.median(np.abs(x - np.median(x)))
            print(f"  sector {sector} line ({len(x)} laps, ~{v * 3.6:.0f} km/h): {name:5} s = {np.median(x):7.1f} m, "
                  f"spread {spread:.2f} m = {spread / v * 1000:.0f} ms")


if __name__ == "__main__":
    main(*sys.argv[1:])
