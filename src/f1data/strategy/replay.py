"""A race state at the end of any lap, from `stint_laps` rows: to replay a past race through the
simulator, and the shape a live feed has to fill.

For an honest replay, fit the model on history plus only this race's laps up to `lap`
(`laps_until`): the race's own wear then comes from what had happened by that lap, and a compound
nobody has run yet borrows its slope and pace offset from other events.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from f1data.strategy.degradation import COMPOUNDS, DegFit
from f1data.strategy.simulate import Car, RaceState
from f1data.strategy.tyres import race_inventory

# Pit loss when neither the race nor the circuit's past races have MIN_STOPS green stops to
# measure it from (silver pit_loss).
DEFAULT_PIT_LOSS_S = 22.0
MIN_STOPS = 5


def laps_until(laps: pd.DataFrame, session_key: int, lap: int) -> pd.DataFrame:
    """What was known after `lap` of the race: other sessions that started before it, and this
    one's laps up to `lap`."""
    first = laps.groupby("session_key")["date_start"].transform("min")
    this = laps["session_key"] == session_key
    start = first.loc[this].min()
    return laps.loc[(~this & (first < start)) | (this & (laps["lap_number"] <= lap))]


def _age(value) -> int:
    """A tyre age; OpenF1 leaves some stints without one, taken as a new set."""
    return 0 if pd.isna(value) else int(value)


def pit_loss_for(pit_loss: pd.DataFrame, session_key: int, lap: int | None = None,
                 circuit_key: int | None = None) -> float:
    """Median cost of the race's green stops done by `lap` (out-lap included); with fewer than
    MIN_STOPS, of the green stops in earlier races at the circuit (`circuit_key`, or that of the
    race's own pit_loss rows when not given: a race with no stops yet needs it passed)."""
    green = pit_loss.loc[~pit_loss["under_neutralisation"] & pit_loss["loss_s"].notna()]
    race = green.loc[green["session_key"] == session_key]
    if lap is not None:
        race = race.loc[race["in_lap"] < lap]  # a stop's cost includes its out-lap, in_lap + 1
    if len(race) >= MIN_STOPS:
        return float(race["loss_s"].median())
    if circuit_key is None:
        own = pit_loss.loc[pit_loss["session_key"] == session_key, "circuit_key"]
        circuit_key = own.iloc[0] if len(own) else None
    if circuit_key is not None:
        past = green.loc[(green["circuit_key"] == circuit_key) & (green["session_key"] < session_key)]
        if len(past) >= MIN_STOPS:
            return float(past["loss_s"].median())
    return DEFAULT_PIT_LOSS_S


def _offset(deg: DegFit, event: int, compound: str) -> float:
    if (event, compound) in deg.compound_offset:
        return deg.compound_offset[(event, compound)]
    vals = [v for (_, c), v in deg.compound_offset.items() if c == compound]
    return float(np.mean(vals)) if vals else 0.0


def state_at(laps: pd.DataFrame, deg: DegFit, session_key: int, lap: int, pit_loss: float,
             stints: pd.DataFrame | None = None) -> RaceState:
    """The race after `lap` laps: each running car's time, tyre, compounds used and pace, and
    with `stints` (every session's, see `tyres`) the sets it has left."""
    race = laps.loc[laps["session_key"] == session_key].sort_values(["driver_number", "lap_number"])
    event = int(race["circuit_key"].iloc[0])
    total = int(race["session_laps"].max())
    upto = race.loc[race["lap_number"] <= lap]
    # The clock at the end of `lap` is the start of the next one.
    ends = (
        race.loc[race["lap_number"] == lap + 1].set_index("driver_number")["date_start"]
    )
    ref = ends.min()
    cars = []
    for d, rows in upto.groupby("driver_number"):
        if d not in ends.index or pd.isna(ends[d]) or rows["lap_number"].max() < lap:
            continue  # retired, or lapped and not yet round
        nxt = race.loc[(race["driver_number"] == d) & (race["lap_number"] == lap + 1)].iloc[0]
        last = rows.iloc[-1]
        if nxt["stint_number"] != last["stint_number"]:
            compound, age, run = nxt["compound"], _age(nxt["tyre_age"]), 0  # stopped on `lap`: on the new set
        else:
            compound, age, run = last["compound"], _age(last["tyre_age"]) + 1, int(last["stint_lap"])
        cars.append(Car(
            driver=int(d),
            team=str(last["team_name"]),
            compound=compound,
            tyre_age=age,
            race_time=(ends[d] - ref).total_seconds(),
            pace=_pace(deg, event, session_key, int(d), rows, compound),
            compounds_used=frozenset(rows["compound"]) | {compound},
            stint_laps=run,
            sets=None if stints is None else race_inventory(
                stints, int(race["meeting_key"].iloc[0]), int(d), lap, race["session_name"].iloc[0]),
        ))
    # The two-compound rule is off once rain tyres have been used, not for a drizzle on slicks.
    wet = bool(upto["compound"].isin(["INTERMEDIATE", "WET"]).any())
    return RaceState(
        event=event, lap=lap, total_laps=total, pit_loss=pit_loss, cars=tuple(cars),
        two_compound_rule=not wet and race["session_name"].iloc[0] == "Race",
    )


def _pace(deg: DegFit, event: int, session_key: int, driver: int, rows: pd.DataFrame, compound: str) -> dict[str, float]:
    """Fresh-tyre pace per dry compound the fit has wear for: the car's latest fitted stint, moved
    to each compound by the event's offsets. A car with no fitted stint yet gets the median of the race's stints (or
    of all races'), each first moved to the MEDIUM scale by its compound's offset."""
    stints = rows.drop_duplicates("stint_number").set_index("stint_number")["compound"]
    # Only stints run by now: a fit on more laps than that mustn't leak later ones.
    fitted = [(k[2], v) for k, v in deg.stint_pace.items()
              if k[0] == session_key and k[1] == driver and k[2] in stints.index]
    if fitted:
        stint, base = max(fitted)
        base -= _offset(deg, event, stints.get(stint, compound))
    else:
        scaled = {k: v - _offset(deg, event, deg.stint_compound[k])
                  for k, v in deg.stint_pace.items() if k in deg.stint_compound}
        field = [v for k, v in scaled.items() if k[0] == session_key]
        base = float(np.median(field or list(scaled.values()) or list(deg.stint_pace.values())))
    fitted_compounds = {c for _, c in deg.event_slope}
    return {c: base + _offset(deg, event, c) for c in COMPOUNDS if c in fitted_compounds}

