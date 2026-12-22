"""The tyre sets a car has for the race, from its stints over the weekend (OpenF1 stints of every
session: compound and tyre_age_at_start).

A stint at age 0 opens a new set; one at a later age carries on the set of that compound whose
laps match it. New sets left = the weekend's ALLOCATION less those opened. Used sets count for
the race if last run in RACE_SESSIONS (qualifying, the sprint sessions) or scrubbed in practice
(SCRUB_LAPS or fewer); other practice sets are taken as handed back. Checked against the sets
cars fitted in 2024-26 races (2026-12-22): new sets 96-99% found, used softs 90%, used mediums
and hards about 65% (the rest had no visible earlier laps in the weekend's stints). Counting
every practice set found hardly more and offered twice the sets.
"""
from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from f1data.strategy.degradation import COMPOUNDS

# Dry sets per car per weekend, as run in 2024-26 (the 95th percentile of new sets opened).
ALLOCATION = {
    "normal": {"SOFT": 8, "MEDIUM": 3, "HARD": 2},
    "sprint": {"SOFT": 6, "MEDIUM": 4, "HARD": 2},
}
RACE_SESSIONS = ("Qualifying", "Sprint Qualifying", "Sprint Shootout", "Sprint")  # Shootout: 2023's name
SCRUB_LAPS = 2


@dataclass(frozen=True)
class TyreSet:
    compound: str
    age: int  # laps already run on it


def _age0(row) -> int:
    """The stint's starting tyre age; OpenF1 leaves some out, taken as a new set."""
    return 0 if pd.isna(row.tyre_age_at_start) else int(row.tyre_age_at_start)


def _stint_laps(row) -> int:
    return int(row.lap_end - row.lap_start + 1) if pd.notna(row.lap_end) and pd.notna(row.lap_start) else 0


class Inventory:
    """Sets a car has run and has left, updated stint by stint."""

    def __init__(self, allocation: dict[str, int]):
        self.new_left = dict(allocation)
        self.used: list[dict] = []  # {"compound", "age", "session"}

    def run(self, compound: str, age0: int, laps: int, session: str) -> None:
        """A stint of `laps` laps on a set of `compound` that had done `age0` laps."""
        if compound not in COMPOUNDS:
            return
        if age0 == 0:
            self.new_left[compound] = max(0, self.new_left.get(compound, 0) - 1)
            self.used.append({"compound": compound, "age": laps, "session": session})
            return
        match = self._find(compound, age0)
        if match is None:  # a set we didn't see opened (missing stint data)
            self.used.append({"compound": compound, "age": age0 + laps, "session": session})
        else:
            match["age"], match["session"] = age0 + laps, session

    def take(self, compound: str, age0: int) -> None:
        """A set fitted in the race (a new one at age 0, else the used one that matches)."""
        if age0 == 0:
            self.new_left[compound] = max(0, self.new_left.get(compound, 0) - 1)
            return
        match = self._find(compound, age0)
        if match is not None:
            self.used.remove(match)

    def _find(self, compound: str, age0: int) -> dict | None:
        same = [s for s in self.used if s["compound"] == compound]
        exact = [s for s in same if s["age"] == age0]
        if exact:
            return exact[0]
        near = [s for s in same if abs(s["age"] - age0) <= 1]
        return min(near, key=lambda s: abs(s["age"] - age0)) if near else None

    def race_sets(self) -> tuple[TyreSet, ...]:
        new = [TyreSet(c, 0) for c in COMPOUNDS for _ in range(self.new_left.get(c, 0))]
        used = [TyreSet(s["compound"], s["age"]) for s in self.used
                if s["session"] in RACE_SESSIONS or s["session"] == "Race" or s["age"] <= SCRUB_LAPS]
        return tuple(new + sorted(used, key=lambda s: (s.compound, s.age)))


def weekend_inventory(stints: pd.DataFrame, meeting_key: int, driver: int, session: str = "Race") -> Inventory:
    """A car's sets at the start of the race (`session`: "Race" or "Sprint"): every stint of the
    weekend's sessions before it.

    `stints` has session_name, session_start, driver_number, stint_number, lap_start, lap_end,
    compound and tyre_age_at_start (OpenF1 stints joined to sessions).
    """
    w = stints.loc[stints["meeting_key"] == meeting_key]
    # From the sessions run so far: sprint qualifying comes first, before any sprint stint.
    sprint = session == "Sprint" or w["session_name"].isin(["Sprint", "Sprint Qualifying", "Sprint Shootout"]).any()
    fmt = "sprint" if sprint else "normal"
    inv = Inventory(ALLOCATION[fmt])
    race_start = w.loc[w["session_name"] == session, "session_start"].min()
    # No stints from the race yet (a feed still filling): everything so far came before it.
    before = w.loc[(w["driver_number"] == driver) & (w["session_name"] != session)
                   & ((w["session_start"] < race_start) if pd.notna(race_start) else True)]
    for row in before.sort_values(["session_start", "stint_number"]).itertuples():
        inv.run(row.compound, _age0(row), _stint_laps(row), row.session_name)
    return inv


def race_inventory(stints: pd.DataFrame, meeting_key: int, driver: int, lap: int,
                   session: str = "Race") -> tuple[TyreSet, ...]:
    """The sets a car has left after `lap` laps of the race (`session`), not counting the one it
    is on."""
    inv = weekend_inventory(stints, meeting_key, driver, session)
    race = stints.loc[(stints["meeting_key"] == meeting_key) & (stints["session_name"] == session)
                      & (stints["driver_number"] == driver)]
    # Every set fitted by the end of `lap`: the start set, and each one after a stop on or before it.
    for row in race.sort_values("stint_number").itertuples():
        if row.stint_number == 1 or row.lap_start <= lap + 1:
            if row.compound in COMPOUNDS:
                inv.take(row.compound, _age0(row))
    return inv.race_sets()
