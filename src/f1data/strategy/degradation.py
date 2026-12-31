"""Tyre degradation from race laps: seconds lost per lap of tyre age, per team and compound, net
of fuel burn, traffic and how hard the car was driven.

Input is the silver `stint_laps` model, green laps only: race laps, and practice long runs if
given (stints with LONG_RUN_MIN_LAPS laps within LONG_RUN_BAND of their median). Teams race a
compound mostly where it works, so race laps alone flatter a compound at circuits where it is
rarely raced (softs were picked in 73% of plans where the circuit had under 100 race laps on
them, against a 12% share raced; 2026-12-22). Practice long runs happen on every compound at
nearly every circuit, so they share the circuit and team terms, with their own slope per
compound for what differs in practice (fuel loads, engine modes, track evolution). The fuel
estimate, compound pace and stint lengths come from race laps only. The fit is lap time against
tyre age within each stint: a stint fixed effect absorbs the car, driver, compound and track state, so
only changes along a stint count. On top of it:

- fuel and track evolution: lap times are corrected by a per-lap gain first. Within a stint lap
  number and tyre age rise together, so the stint fit can't tell that gain from wear; across a
  car's stints it can, because tyre age resets at a stop and lap number doesn't. A wrong gain by
  d shifts every slope by d and each stint's fresh-tyre pace by d x the lap it started, so
  `fit` estimates d from the stints (pace against start lap, within each car's race, with the
  compound offsets) and refits. Pass `fuel_s_per_lap` to fix the gain instead.
- a slope per compound, with a deviation per circuit (each circuit wears tyres differently;
  years at a circuit pool, so a race borrows last year's wear until its own laps say otherwise)
  and one per team, each shrunk towards zero by a prior worth `circuit_prior_laps` or
  `team_prior_laps` laps: with that many green laps on the compound, a circuit or team sits
  halfway. Without it, a compound a few cars have run for a few laps gets a wild slope.
- one age² term per compound for the bend, floored at 0: wear doesn't ease with age.
- a fresh-tyre term per compound for the first flying laps on a new set (ages 1 to FRESH_LAPS):
  they run quicker than the linear wear says, which is much of what an undercut gains.
- traffic: indicators for a mean gap to the car ahead under TRAFFIC_NEAR_S, and between that and
  TRAFFIC_FAR_S. Dirty air costs lap time and heats tyres.
- management: the MANAGEMENT columns of `lap_telemetry`, centred on their means. Holding them
  fixed gives the wear at a constant driving style, not the wear a team chose to show by
  managing. Only lift-and-coast is in: worn tyres cost traction, so less time flat out is partly
  the wear itself, and controlling for full_throttle_share reshuffled the teams (2024-26 check,
  2026-12-22).

The fit also keeps how long teams ran each compound at each circuit (MAX_AGE_QUANTILE of the
tyre age finished stints in dry races ended at): race data shows the cliff rarely, because teams stop before it, so
that length is the practical limit a plan must respect.

Laps further than OUTLIER_MADS robust deviations from the first fit are dropped, then it is
refitted.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

# Starting guess for the seconds a lap gets quicker per lap (fuel burn, about 0.03 s per kg at
# about 1.7 kg a lap for 2022-25 cars, plus track evolution); `fit` estimates the real one.
FUEL_S_PER_LAP = 0.055
TRAFFIC_NEAR_S = 1.0
TRAFFIC_FAR_S = 2.0
TEAM_PRIOR_LAPS = 150
CIRCUIT_PRIOR_LAPS = 150
OUTLIER_MADS = 4.0
MAX_AGE_QUANTILE = 0.9
MIN_MAX_AGE_STINTS = 5
MIN_SHARED_CARS = 3
FRESH_LAPS = 2
LONG_RUN_MIN_LAPS = 6
LONG_RUN_BAND = 0.02
COMPOUNDS = ("SOFT", "MEDIUM", "HARD")
MANAGEMENT = ("coast_share",)

_STINT_KEY = ["session_key", "driver_number", "stint_number"]
_EVENT = "circuit_key"


@dataclass
class DegFit:
    """A fitted degradation model. Slopes in seconds per lap of tyre age."""

    event_slope: dict[tuple[int, str], float]
    quad: dict[str, float]
    team_dev: dict[tuple[str, str], float]
    controls: dict[str, float]
    stint_pace: dict[tuple, float]  # on the stint's own compound
    compound_offset: dict[tuple[int, str], float]
    team_laps: dict[tuple[str, str], int]
    resid_sd: float
    fuel_s_per_lap: float
    max_age: dict[tuple[int, str], int] = field(default_factory=dict)
    fresh: dict[str, float] = field(default_factory=dict)
    fuel_error: float | None = None  # how far fuel_s_per_lap looks too high, from the stints
    practice_dev: dict[str, float] = field(default_factory=dict)  # practice slope minus race, per compound
    dropped: int = 0
    means: dict[str, float] = field(default_factory=dict)
    stint_compound: dict[tuple, str] = field(default_factory=dict)  # the compound of each stint_pace

    def slope(self, event: int, team: str, compound: str) -> float:
        """Linear wear for a team on a compound at an event: the event's base plus the team's."""
        if (event, compound) in self.event_slope:
            base = self.event_slope[(event, compound)]
        else:
            # A compound not run at this event: the mean of its slopes elsewhere.
            others = [v for (_, c), v in self.event_slope.items() if c == compound]
            if not others:
                raise KeyError(f"no laps on {compound} to estimate its wear")
            base = float(np.mean(others))
        return base + self.team_dev.get((team, compound), 0.0)

    def max_tyre_age(self, event: int, compound: str) -> int | None:
        """The longest teams ran the compound at the circuit (or anywhere, if not there)."""
        if (event, compound) in self.max_age:
            return self.max_age[(event, compound)]
        others = [v for (_, c), v in self.max_age.items() if c == compound]
        return int(np.median(others)) if others else None

    def wear(self, event: int, team: str, compound: str, age) -> np.ndarray:
        """Seconds added to a lap by tyre age `age` (scalar or array) over a fresh set: linear wear,
        the bend, and the fresh-tyre gain (negative) on the first flying laps."""
        age = np.asarray(age, dtype=float)
        return (self.slope(event, team, compound) * age + self.quad.get(compound, 0.0) * age**2
                + self.fresh.get(compound, 0.0) * ((age >= 1) & (age <= FRESH_LAPS)))

    def team_table(self) -> pd.DataFrame:
        """Each team's wear per compound relative to the field (s/lap of tyre age), with laps."""
        rows = [
            {"team_name": t, "compound": c, "dev_s_per_lap": v, "laps": self.team_laps.get((t, c), 0)}
            for (t, c), v in self.team_dev.items()
        ]
        return pd.DataFrame(rows).sort_values(["compound", "dev_s_per_lap"]).reset_index(drop=True)


def _features(df: pd.DataFrame, controls: bool, means: dict[str, float]) -> tuple[list[str], pd.DataFrame]:
    age = df["tyre_age"].astype(float)
    cols: dict[str, pd.Series] = {}
    for comp in sorted(df["compound"].unique()):
        cols[f"comp|{comp}"] = age.where(df["compound"] == comp, 0.0)
    for (event, comp), idx in df.groupby([_EVENT, "compound"]).groups.items():
        s = pd.Series(0.0, index=df.index)
        s.loc[idx] = age.loc[idx]
        cols[f"base|{event}|{comp}"] = s
    fresh = age.between(1, FRESH_LAPS).astype(float)
    for comp in sorted(df["compound"].unique()):
        mask = df["compound"] == comp
        cols[f"quad|{comp}"] = (age**2).where(mask, 0.0)
        cols[f"fresh|{comp}"] = fresh.where(mask, 0.0)
    if df["practice"].any():
        for comp in sorted(df["compound"].unique()):
            cols[f"prac|{comp}"] = age.where(df["practice"] & (df["compound"] == comp), 0.0)
    for (team, comp), idx in df.groupby(["team_name", "compound"]).groups.items():
        s = pd.Series(0.0, index=df.index)
        s.loc[idx] = age.loc[idx]
        cols[f"team|{team}|{comp}"] = s
    if controls:
        gap = df["gap_ahead_avg_s"]
        cols["ctl|traffic_near"] = (gap < TRAFFIC_NEAR_S).astype(float)
        cols["ctl|traffic_far"] = ((gap >= TRAFFIC_NEAR_S) & (gap < TRAFFIC_FAR_S)).astype(float)
        for c, m in means.items():
            cols[f"ctl|{c}"] = df[c].fillna(m) - m
    X = pd.DataFrame(cols, index=df.index)
    return list(X.columns), X


def _solve(df: pd.DataFrame, controls: bool, means: dict[str, float], team_prior_laps: float,
           circuit_prior_laps: float):
    """Least squares within stints (each stint demeaned), ridge on the circuit and team
    deviations: priors worth so many laps of the typical within-stint spread of tyre age."""
    names, X = _features(df, controls, means)
    keys = [df[k] for k in _STINT_KEY]
    Xd = (X - X.groupby(keys).transform("mean")).to_numpy(dtype=float)
    yd = (df["y"] - df["y"].groupby(keys).transform("mean")).to_numpy()
    age_var = float(np.mean((df["tyre_age"] - df["tyre_age"].groupby(keys).transform("mean")) ** 2))
    prior = {"team": team_prior_laps, "base": circuit_prior_laps}
    pen = np.array([prior.get(n.split("|")[0], 1e-9 / age_var) * age_var for n in names])
    beta = np.linalg.solve(Xd.T @ Xd + np.diag(pen), Xd.T @ yd)
    return names, X, beta, yd - Xd @ beta


def fit(
    laps: pd.DataFrame,
    *,
    controls: bool = True,
    fuel_s_per_lap: float | None = None,
    team_prior_laps: float = TEAM_PRIOR_LAPS,
    circuit_prior_laps: float = CIRCUIT_PRIOR_LAPS,
) -> DegFit:
    """Fit degradation on race laps from `stint_laps` (green ones for the wear, all for max_age).

    `stint_laps` has every session: races and sprints are fitted, with practice long runs if they
    are in it. Qualifying and testing laps are left out here.

    `controls=False` leaves out traffic and management, to see what they change. With
    `fuel_s_per_lap` None, the per-lap gain is estimated from the stints (see the module doc).
    """
    kw = dict(controls=controls, team_prior_laps=team_prior_laps, circuit_prior_laps=circuit_prior_laps)
    # Wear is keyed on the circuit: a lap whose meeting has no circuit can't be placed. A null
    # also turns the column to float, which would leak into the feature names.
    laps = _fitted_sessions(laps)
    laps = laps.loc[laps[_EVENT].notna()].astype({_EVENT: "int64"}).reset_index(drop=True)
    if fuel_s_per_lap is not None:
        return _fit(laps, fuel_s_per_lap=fuel_s_per_lap, **kw)
    first = _fit(laps, fuel_s_per_lap=FUEL_S_PER_LAP, **kw)
    if first.fuel_error is None:
        return first
    return _fit(laps, fuel_s_per_lap=FUEL_S_PER_LAP - first.fuel_error, **kw)


def _fitted_sessions(laps: pd.DataFrame) -> pd.DataFrame:
    """Laps of races, sprints and a race weekend's practice. Testing is session_type Practice too,
    with sessions named "Day 1" and so on."""
    if "session_type" in laps:
        laps = laps.loc[laps["session_type"].isin(["Race", "Practice"])]
    if "session_name" in laps:
        laps = laps.loc[~laps["session_name"].str.startswith("Day ", na=False)]
    return laps


def long_runs(laps: pd.DataFrame) -> pd.DataFrame:
    """Practice laps that make up long runs: within LONG_RUN_BAND of their stint's median lap, in
    stints with at least LONG_RUN_MIN_LAPS of them (push laps and cool-down laps drop out)."""
    g = laps.groupby(_STINT_KEY)["lap_duration"]
    med = g.transform("median")
    run = laps.loc[(laps["lap_duration"] - med).abs() <= LONG_RUN_BAND * med]
    return run.loc[run.groupby(_STINT_KEY)["lap_duration"].transform("size") >= LONG_RUN_MIN_LAPS]


def _fit(laps: pd.DataFrame, *, controls: bool, fuel_s_per_lap: float, team_prior_laps: float,
         circuit_prior_laps: float) -> DegFit:
    is_prac = laps["session_type"].eq("Practice") if "session_type" in laps else pd.Series(False, index=laps.index)
    practice, laps = laps.loc[is_prac], laps.loc[~is_prac]
    # Only finished, dry stints: one still running hasn't shown its length, and a wet race cuts
    # them short. A circuit needs MIN_MAX_AGE_STINTS of them on a compound for its own limit.
    dry = ~laps.groupby("session_key")["rainfall"].transform("any") if "rainfall" in laps else True
    # Sprints are session_type Race too, but their flag ends stints a third of the way into a set.
    sprint = laps["session_name"].eq("Sprint") if "session_name" in laps else False
    stints = laps.loc[laps["compound"].isin(COMPOUNDS) & dry & ~sprint].groupby(_STINT_KEY + [_EVENT, "compound"])
    ends = stints["tyre_age"].max()
    ends = ends[_finished(laps).reindex(ends.index.droplevel([_EVENT, "compound"])).fillna(False).to_numpy(dtype=bool)]
    ends = ends.groupby(level=[_EVENT, "compound"])
    max_age = ends.quantile(MAX_AGE_QUANTILE).round().astype(int)[ends.size() >= MIN_MAX_AGE_STINTS]
    green = lambda d: d.loc[d["is_green"] & d["compound"].isin(COMPOUNDS)].dropna(
        subset=["lap_duration", "tyre_age", "team_name"])
    df = green(laps)
    df = df.loc[df.groupby(_STINT_KEY)["lap_duration"].transform("size") >= 3].assign(practice=False)
    if len(practice):
        df = pd.concat([df, long_runs(green(practice)).assign(practice=True)])
    if df.empty:
        raise ValueError("no green laps to fit")
    df["y"] = df["lap_duration"] + fuel_s_per_lap * df["lap_number"]
    # A control with no data at all (no car_data extracted for these races) is left out.
    means = {c: float(df[c].mean()) for c in MANAGEMENT if controls and df[c].notna().any()}

    names, X, beta, resid = _solve(df, controls, means, team_prior_laps, circuit_prior_laps)
    mad = float(np.median(np.abs(resid - np.median(resid)))) * 1.4826
    keep = np.abs(resid) <= OUTLIER_MADS * mad
    dropped = int((~keep).sum())
    if dropped:
        df = df.loc[keep]
        df = df.loc[df.groupby(_STINT_KEY)["lap_duration"].transform("size") >= 3]
        names, X, beta, resid = _solve(df, controls, means, team_prior_laps, circuit_prior_laps)

    coef = dict(zip(names, beta))
    comp_slope = {n.split("|")[1]: v for n, v in coef.items() if n.startswith("comp|")}
    event_slope = {(int(n.split("|")[1]), n.split("|")[2]): comp_slope[n.split("|")[2]] + v
                   for n, v in coef.items() if n.startswith("base|")}
    fresh = {n.split("|")[1]: min(v, 0.0) for n, v in coef.items() if n.startswith("fresh|")}
    quad = {n.split("|")[1]: max(v, 0.0) for n, v in coef.items() if n.startswith("quad|")}
    team_dev = {(n.split("|")[1], n.split("|")[2]): v for n, v in coef.items() if n.startswith("team|")}
    ctl = {n.split("|")[1]: v for n, v in coef.items() if n.startswith("ctl|")}

    practice_dev = {n.split("|")[1]: v for n, v in coef.items() if n.startswith("prac|")}

    # Each race stint's pace on fresh tyres, in clean air, at typical management, before fuel burn,
    # with the bend and fresh-tyre terms as wear() applies them (clipped), so pace + wear = lap.
    used = np.array([quad[n.split("|")[1]] if n.startswith("quad|") else
                     fresh[n.split("|")[1]] if n.startswith("fresh|") else b for n, b in zip(names, beta)])
    level = (df["y"] - X.to_numpy() @ used)[~df["practice"]]
    X, df = X.loc[~df["practice"]], df.loc[~df["practice"]]
    stint_pace = level.groupby([df[k] for k in _STINT_KEY]).mean()
    pace = stint_pace.rename("pace").reset_index()
    first = df.groupby(_STINT_KEY)[[_EVENT, "compound"]].first().reset_index()
    start = (df["lap_number"] - df["tyre_age"]).groupby([df[k] for k in _STINT_KEY]).mean().rename("start").reset_index()
    pace = pace.merge(first, on=_STINT_KEY).merge(start, on=_STINT_KEY)

    team_laps = df.groupby(["team_name", "compound"]).size().to_dict()
    return DegFit(
        event_slope=event_slope,
        quad=quad,
        team_dev=team_dev,
        controls=ctl,
        stint_pace={tuple(k): float(v) for k, v in stint_pace.items()},
        stint_compound={tuple(r[:3]): r[3] for r in first[_STINT_KEY + ["compound"]].itertuples(index=False)},
        compound_offset=_compound_offsets(pace),
        team_laps={k: int(v) for k, v in team_laps.items()},
        max_age={(int(e), c): int(v) for (e, c), v in max_age.items()},
        fresh=fresh,
        resid_sd=float(np.std(resid)),
        fuel_s_per_lap=fuel_s_per_lap,
        fuel_error=_fuel_error(pace),
        practice_dev=practice_dev,
        dropped=dropped,
        means=means,
    )


def _finished(laps: pd.DataFrame) -> pd.Series:
    """Per stint (_STINT_KEY), whether it ran its course: the car changed tyres after it, or it
    was the car's last stint and the car took the flag. A drive-through isn't a stint's end, and
    a lapped car takes the flag short of the leader's lap count: it counts as finishing when its
    last lap started no earlier than half a lap before the leader's did."""
    car = ["session_key", "driver_number"]
    later = laps["stint_number"] < laps.groupby(car)["stint_number"].transform("max")
    if "date_start" in laps:
        flag = laps.loc[laps["lap_number"] >= laps["session_laps"]].groupby("session_key")["date_start"].min()
        half = pd.to_timedelta(laps.groupby("session_key")["lap_duration"].transform("median") / 2, unit="s")
        took = laps.groupby(car)["date_start"].transform("max") >= laps["session_key"].map(flag) - half
    else:
        took = laps.groupby(car)["lap_number"].transform("max") >= laps["session_laps"]
    return (later | took).groupby([laps[k] for k in _STINT_KEY]).any()


def _fuel_error(pace: pd.DataFrame) -> float | None:
    """How much the per-lap gain used looks too high: the slope of stint pace on the lap the
    stint started (at tyre age 0), within each car's race, alongside an offset per circuit and
    compound. None without cars that ran several stints."""
    p = pace.loc[pace.groupby(["session_key", "driver_number"])["pace"].transform("size") >= 2]
    if p.empty:
        return None
    dummies = pd.get_dummies(p[_EVENT].astype(str) + "|" + p["compound"], dtype=float)
    X = pd.concat([p[["start"]].astype(float), dummies], axis=1)
    keys = [p["session_key"], p["driver_number"]]
    Xd = (X - X.groupby(keys).transform("mean")).to_numpy(dtype=float)
    yd = (p["pace"] - p["pace"].groupby(keys).transform("mean")).to_numpy(dtype=float)
    sol, *_ = np.linalg.lstsq(Xd, yd, rcond=None)
    return float(sol[0])


def _compound_offsets(pace: pd.DataFrame) -> dict[tuple[int, str], float]:
    """Fresh-tyre pace of each compound at each circuit relative to its MEDIUM, from cars that ran
    both in a race: stint pace = car-race level + compound offset. A compound fewer than
    MIN_SHARED_CARS cars have paired with the reference gets no offset here (the comparison isn't
    there to make), and borrows one from other circuits. A circuit where MEDIUM wasn't raced is
    measured against its most-run compound, then put on the MEDIUM scale by that compound's mean
    offset at the other circuits (left out if it has none), so offsets average across circuits."""
    out: dict[tuple[int, str], float] = {}
    no_medium: dict[int, str] = {}
    for event, p in pace.groupby(_EVENT):
        comps = list(p["compound"].value_counts().index)
        ref = "MEDIUM" if "MEDIUM" in comps else comps[0]
        if ref != "MEDIUM":
            no_medium[int(event)] = ref
        out[(int(event), ref)] = 0.0
        ran = p.groupby(["session_key", "driver_number"])["compound"].agg(set)
        others = [c for c in comps if c != ref and sum({ref, c} <= s for s in ran) >= MIN_SHARED_CARS]
        if not others:
            continue
        use = {ref, *others}
        cars = [k for k, s in ran.items() if len(s & use) >= 2]
        p = p.loc[p["compound"].isin(use) & pd.Series(list(zip(p["session_key"], p["driver_number"])), index=p.index).isin(cars)]
        ci = {k: i for i, k in enumerate(cars)}
        A = np.zeros((len(p), len(cars) + len(others)))
        for r, (s, d, c) in enumerate(zip(p["session_key"], p["driver_number"], p["compound"])):
            A[r, ci[(s, d)]] = 1.0
            if c != ref:
                A[r, len(cars) + others.index(c)] = 1.0
        sol, *_ = np.linalg.lstsq(A, p["pace"].to_numpy(), rcond=None)
        for i, c in enumerate(others):
            out[(int(event), c)] = float(sol[len(cars) + i])
    for event, ref in no_medium.items():
        shift = [v for (e, c), v in out.items() if c == ref and e not in no_medium]
        own = {k: v for k, v in out.items() if k[0] == event}
        for k in own:
            del out[k]
        if shift:
            out.update({k: v + float(np.mean(shift)) for k, v in own.items()})
    return out
