"""crossing_times on a real session: lap times from its line crossings vs OpenF1 lap_duration.

    python scripts/track_position/crossing_check.py DATA_DIR SESSION_KEY
"""
import sys
import time

import numpy as np
from common import Session, iso_secs

from f1data.multiviewer.track_position import crossing_times


def main(data_dir: str, session_key: str) -> None:
    sess = Session(data_dir, int(session_key))
    methods = ("linear", "speed_fit", "position_fit")
    errs, took = {m: [] for m in methods}, 0.0
    for drv, _, _, _, (t, s, off, _) in sess.matched():
        tc, v = sess.wheel_speed(drv)
        start = time.perf_counter()
        passes = crossing_times(t, s, off, tc, v, sess.lap_length, [0.0])
        took += time.perf_counter() - start
        line = passes["linear"]
        for lap in sess.clean_laps():
            if lap["driver_number"] != drv or not lap.get("lap_duration") or not len(line):
                continue
            k = np.argmin(np.abs(line - iso_secs(lap["date_start"])))
            if abs(line[k] - iso_secs(lap["date_start"])) > 1 or k + 1 >= len(line):
                continue
            # A crossing missing in between would make this two laps.
            if abs(line[k + 1] - line[k] - lap["lap_duration"]) > 2:
                continue
            for m in methods:
                errs[m].append(passes[m][k + 1] - passes[m][k] - lap["lap_duration"])
    print(f"session {session_key}: {len(errs['linear'])} laps, crossing_times {took:.1f} s; "
          "lap time minus lap_duration, ms")
    for m in methods:
        e = np.array(errs[m]) * 1000
        e = e[~np.isnan(e)]
        if not len(e):
            print(f"  {m:12} no laps")
            continue
        print(f"  {m:12} median {np.median(e):6.1f}  MAE {np.mean(np.abs(e)):5.1f}  "
              f"p95 {np.percentile(np.abs(e), 95):6.1f}  max {np.abs(e).max():6.1f}  ({len(e)} laps)")


if __name__ == "__main__":
    main(*sys.argv[1:])
