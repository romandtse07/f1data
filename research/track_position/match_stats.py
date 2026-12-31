"""How a session matches: samples placed, time taken, offsets from the line.

    python research/track_position/match_stats.py DATA_DIR SESSION_KEY
"""
import sys
import time

import numpy as np
from common import Session


def main(data_dir: str, session_key: str) -> None:
    sess = Session(data_dir, int(session_key))
    start = time.perf_counter()
    rows, offsets = [], []
    for drv, _, _, _, (t, s, off, g) in sess.matched():
        no_position = (g.x.values == 0) & (g.y.values == 0)
        unplaced = np.isnan(s) & ~no_position
        on_track = ~np.isnan(off) & (np.abs(off) < 5)
        offsets.append(off[on_track])
        rows.append((drv, len(t), no_position.sum(), unplaced.sum(), np.median(np.diff(t))))
    took = time.perf_counter() - start
    print(f"session {sess.session_key}: {len(sess.location):,} samples, {len(rows)} drivers, "
          f"lap {sess.lap_length:.1f} m, matched in {took:.1f} s")
    print("driver  samples  x=y=0  unplaced  median interval")
    for drv, n, zero, unplaced, dt in rows:
        print(f"{drv:>6} {n:>8} {zero:>6} {unplaced:>9} {dt:>12.3f} s")
    o = np.abs(np.concatenate(offsets))
    print("on-track |offset| percentiles 50/90/99: " + " / ".join(f"{p:.2f} m" for p in np.percentile(o, [50, 90, 99])))


if __name__ == "__main__":
    main(*sys.argv[1:])
