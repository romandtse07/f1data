"""Loading a fetch_session.py folder, and matching it, for the other scripts here."""
import json
import sys
from pathlib import Path

import numpy as np
import pyarrow.csv as pc
import pyarrow.parquet as pq

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from f1data.track.position import match_to_centerline  # noqa: E402


def secs(col) -> np.ndarray:
    """A tz-aware datetime column as epoch seconds."""
    return col.dt.tz_convert("UTC").dt.tz_localize(None).values.astype("datetime64[us]").astype("int64") / 1e6


def iso_secs(value: str) -> float:
    return np.datetime64(value[:26]).astype("datetime64[us]").astype("int64") / 1e6


class Session:
    def __init__(self, data_dir: str, session_key: int):
        d = Path(data_dir)
        self.session_key = session_key
        self.location = pq.read_table(d / f"location_{session_key}.parquet").to_pandas().sort_values("date")
        self.car_data = pq.read_table(d / f"car_data_{session_key}.parquet",
                                      columns=["date", "driver_number", "speed"]).to_pandas().sort_values("date")
        cl = pc.read_csv(d / "centerline.csv").to_pandas()
        self.lap_length = float(cl.lap_length_m[0])
        self.centerline = (cl.x_m.values, cl.y_m.values, cl.s_m.values, cl.heading_rad.values, self.lap_length)
        laps = [json.loads(p) for p in pq.read_table(d / "laps.parquet").to_pandas()["payload"]]
        self.laps = [lap for lap in laps if lap["session_key"] == session_key]
        self.pit_out = {(lap["driver_number"], lap["lap_number"]) for lap in self.laps if lap.get("is_pit_out_lap")}

    def clean_laps(self):
        """Laps whose time is comparable: not lap 1, not an out-lap, not an in-lap (they end on the pit lane's line)."""
        for lap in self.laps:
            if (lap["lap_number"] == 1 or lap.get("is_pit_out_lap") or not lap.get("date_start")
                    or (lap["driver_number"], lap["lap_number"] + 1) in self.pit_out):
                continue
            yield lap

    def matched(self, max_offset: float = 5.0):
        """Per driver: (t, s, z, all samples' t, s, offset), on-track samples first, de-duplicated in time."""
        for drv, g in self.location.groupby("driver_number"):
            t = secs(g.date)
            s, off = match_to_centerline(t, g.x.values / 10, g.y.values / 10, *self.centerline)
            ok = ~np.isnan(s) & (np.abs(off) < max_offset)
            tt, first = np.unique(t[ok], return_index=True)
            yield drv, tt, s[ok][first], (g.z.values[ok] / 10)[first], (t, s, off, g)

    def wheel_speed(self, drv):
        """(t, speed m/s) from car_data, de-duplicated in time."""
        c = self.car_data[self.car_data.driver_number == drv]
        t, first = np.unique(secs(c.date), return_index=True)
        return t, c.speed.values[first] / 3.6


def runs(t, s, lap_length, max_gap=2.0, min_samples=5):
    """Stretches without long gaps or backward jumps, as (indices, unwrapped distance)."""
    for idx in np.split(np.arange(len(t)), np.flatnonzero(np.diff(t) > max_gap) + 1):
        if len(idx) < min_samples:
            continue
        dist = np.unwrap(s[idx], period=lap_length)
        if np.any(np.diff(dist) <= -5):
            continue
        yield idx, np.maximum.accumulate(dist)
