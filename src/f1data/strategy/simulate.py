"""Pit strategy from a race state: the best remaining plans for a car, and what the order looks
like lap by lap if given cars stop when and onto what a scenario says.

A car's lap = its fresh-tyre pace on the compound + wear at its tyre age (`DegFit.wear`) - fuel
burnt so far, plus the pit loss on an in-lap (the stop's whole cost: in-lap and out-lap). A plan
is the stops still to make, `((in_lap, compound), ...)`. Each stop takes the freshest set of
the compound the car has left (`Car.sets`, from `tyres`), which starts the next lap at that
set's age; a plan needing a set the car hasn't got is out. A car without `sets` has new ones of
everything. In a dry race a car must have run two compounds by the flag (`two_compound_rule`).

`best_plans` scores plans by the car's own race time, as if the track were empty. `scenario`
runs the field together: a car that closes within MIN_GAP_S of the car ahead is held there
unless it is OVERTAKE_DELTA_S a lap quicker, so a stop that rejoins in traffic shows its cost.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from itertools import combinations, product

import numpy as np
import pandas as pd

from f1data.strategy.degradation import COMPOUNDS, DegFit
from f1data.strategy.tyres import TyreSet

MIN_STINT_LAPS = 5
MIN_GAP_S = 0.3
OVERTAKE_DELTA_S = 0.8

Plan = tuple[tuple[int, str], ...]


@dataclass(frozen=True)
class Car:
    driver: int
    team: str
    compound: str
    tyre_age: int  # laps on the current set at the end of the last completed lap
    race_time: float  # seconds from the start to the end of the last completed lap
    pace: dict[str, float]  # fresh-tyre lap time per compound, before any fuel burn
    compounds_used: frozenset[str] = frozenset()
    sets: tuple[TyreSet, ...] | None = None  # sets left, not counting the one on the car
    stint_laps: int | None = None  # race laps on the current set; None: tyre_age (a new set)


def set_ages(car: Car, plan: Plan) -> list[int] | None:
    """The age of the set each stop fits (the freshest of the compound left), or None when the
    car runs out of a compound the plan needs."""
    if car.sets is None:
        return [0] * len(plan)
    pool = list(car.sets)
    ages = []
    for _, comp in plan:
        have = [s for s in pool if s.compound == comp]
        if not have:
            return None
        pick = min(have, key=lambda s: s.age)
        pool.remove(pick)
        ages.append(pick.age)
    return ages


@dataclass(frozen=True)
class RaceState:
    event: int  # circuit_key, for the circuit's wear
    lap: int  # laps completed
    total_laps: int
    pit_loss: float
    cars: tuple[Car, ...]
    two_compound_rule: bool = True

    def car(self, driver: int) -> Car:
        return next(c for c in self.cars if c.driver == driver)


@dataclass(frozen=True)
class PlanResult:
    plan: Plan
    race_time: float
    delta: float = 0.0  # seconds slower than the best plan


@dataclass
class Model:
    """What a lap costs: the degradation fit plus the fuel correction it was made with."""

    deg: DegFit
    fuel_s_per_lap: float = field(init=False)

    def __post_init__(self):
        self.fuel_s_per_lap = self.deg.fuel_s_per_lap

    def stint_time(self, event: int, car: Car, compound: str, first_lap: int, start_age: int, n: int) -> float:
        """Seconds for laps first_lap .. first_lap + n - 1 on `compound` starting at start_age."""
        if n <= 0:
            return 0.0
        laps = np.arange(first_lap, first_lap + n)
        ages = np.arange(start_age, start_age + n)
        return float(
            n * car.pace[compound]
            + self.deg.wear(event, car.team, compound, ages).sum()
            - self.fuel_s_per_lap * laps.sum()
        )

    def lap_times(self, state: RaceState, car: Car, plan: Plan) -> np.ndarray:
        """Each remaining lap's time (laps state.lap + 1 .. total) under `plan`, stops included."""
        out = np.empty(state.total_laps - state.lap)
        comp, age, stops = car.compound, car.tyre_age, dict(plan)
        fit_age = dict(zip(stops, set_ages(car, plan) or [0] * len(plan)))
        for i, lap in enumerate(range(state.lap + 1, state.total_laps + 1)):
            out[i] = (
                car.pace[comp]
                + float(self.deg.wear(state.event, car.team, comp, age))
                - self.fuel_s_per_lap * lap
            )
            age += 1
            if lap in stops:
                out[i] += state.pit_loss
                comp, age = stops[lap], fit_age[lap]
        return out


def plan_time(model: Model, state: RaceState, car: Car, plan: Plan) -> float:
    """Race time at the flag under `plan`, track empty."""
    t, lap, comp, age = car.race_time, state.lap + 1, car.compound, car.tyre_age
    for (in_lap, new), new_age in zip(plan, set_ages(car, plan) or [0] * len(plan)):
        n = in_lap - lap + 1
        t += model.stint_time(state.event, car, comp, lap, age, n) + state.pit_loss
        lap, comp, age = in_lap + 1, new, new_age
    return t + model.stint_time(state.event, car, comp, lap, age, state.total_laps - lap + 1)


def _legal(state: RaceState, car: Car, plan: Plan, deg: DegFit | None = None) -> bool:
    ages = set_ages(car, plan)
    if ages is None:
        return False
    if deg is not None and not _within_max_age(state, car, plan, deg, ages):
        return False
    if not state.two_compound_rule:
        return True
    used = set(car.compounds_used) | {car.compound} | {c for _, c in plan}
    return len(used & set(COMPOUNDS)) >= 2


def _within_max_age(state: RaceState, car: Car, plan: Plan, deg: DegFit, ages: list[int]) -> bool:
    """No set run past the age teams ran that compound to at the circuit (`max_age` is the tyre
    age on a stint's last lap, so the set's age during its last lap here). A set already past it
    may still do one more lap: it comes off at the next stop."""
    lap, comp, age = state.lap, car.compound, car.tyre_age
    stops = [(end, new, a) for (end, new), a in zip(plan, ages)] + [(state.total_laps, None, 0)]
    for i, (end, new, new_age) in enumerate(stops):
        limit = deg.max_tyre_age(state.event, comp)
        if limit is not None and i == 0:
            limit = max(limit, car.tyre_age)
        if limit is not None and age + end - lap - 1 > limit:
            return False
        lap, comp, age = end, new, new_age
    return True


def enumerate_plans(
    state: RaceState, car: Car, max_stops: int = 2, compounds=COMPOUNDS, min_stint: int = MIN_STINT_LAPS,
    deg: DegFit | None = None,
):
    """Every plan of up to max_stops stops, no stint (the current one included) shorter than
    min_stint, legal under the two-compound rule. The current stint counts from its start. With
    `deg`, no set runs past its circuit's max_tyre_age either."""
    # A used set's age counts laps from qualifying or practice: the stint is the race laps on it.
    done = car.tyre_age if car.stint_laps is None else car.stint_laps
    first = max(state.lap + 1, state.lap + min_stint - done)
    last = state.total_laps - min_stint
    laps = range(first, last + 1)
    for k in range(0, max_stops + 1):
        for stop_laps in combinations(laps, k):
            if any(b - a < min_stint for a, b in zip(stop_laps, stop_laps[1:])):
                continue
            for comps in product(compounds, repeat=k):
                plan = tuple(zip(stop_laps, comps))
                if _legal(state, car, plan, deg):
                    yield plan


def best_plans(
    model: Model, state: RaceState, driver: int, top: int = 5, max_stops: int = 2, compounds=COMPOUNDS
) -> list[PlanResult]:
    """The `top` quickest plans for a car, track empty, with how much slower each is than the best.
    Empty when no legal plan fits in the laps left, or the car is on a compound the fit has no
    pace for (intermediates, wets)."""
    car = state.car(driver)
    if car.compound not in car.pace:
        return []
    compounds = [c for c in compounds if c in car.pace]
    scored = sorted(
        (PlanResult(p, plan_time(model, state, car, p)) for p in enumerate_plans(state, car, max_stops, compounds, deg=model.deg)),
        key=lambda r: r.race_time,
    )[:top]
    if not scored:
        return []
    best = scored[0].race_time
    return [PlanResult(r.plan, r.race_time, r.race_time - best) for r in scored]


def _fallback_plan(model: Model, state: RaceState, car: Car) -> Plan:
    """The car's best plan; failing that, the best with new sets of everything and no max tyre
    age; failing that (too few laps left to stop legally), no stop."""
    best = best_plans(model, state, car.driver, top=1)
    if best:
        return best[0].plan
    free = replace(car, sets=None)
    compounds = [c for c in COMPOUNDS if c in car.pace]
    plans = enumerate_plans(state, free, compounds=compounds)
    return min(plans, key=lambda p: plan_time(model, state, free, p), default=())


def scenario(model: Model, state: RaceState, plans: dict[int, Plan] | None = None) -> pd.DataFrame:
    """Run the field to the flag: cars in `plans` stop as given, the rest on their best plan. A car
    with no legal plan (its inferred sets run short, or every plan breaks a max tyre age) takes
    the best one with new sets of everything and no age limit: still a legal race, not a car
    that never stops. A car on a compound the fit has no pace for can't be run: ValueError.

    Returns one row per lap and car: race_time, position, gap_ahead, compound, tyre_age, pitted.
    """
    wet = [c.driver for c in state.cars if c.compound not in c.pace]
    if wet:
        raise ValueError(f"no pace for the compound cars {wet} are on: the fit covers {COMPOUNDS}")
    plans = dict(plans or {})
    for car in state.cars:
        if car.driver not in plans:
            plans[car.driver] = _fallback_plan(model, state, car)
    times = {c.driver: model.lap_times(state, c, plans[c.driver]) for c in state.cars}
    clock = {c.driver: c.race_time for c in state.cars}
    tyre = {c.driver: (c.compound, c.tyre_age) for c in state.cars}
    stops = {d: dict(p) for d, p in plans.items()}
    fit_age = {c.driver: dict(zip(stops[c.driver], set_ages(c, plans[c.driver]) or [0] * len(plans[c.driver])))
               for c in state.cars}
    rows = []
    for i, lap in enumerate(range(state.lap + 1, state.total_laps + 1)):
        order = sorted(clock, key=clock.get)
        new: dict[int, float] = {}
        for pos, d in enumerate(order):
            free = clock[d] + times[d][i]
            # Held behind any car ahead it would catch but isn't quick enough to pass this lap
            # (not just the next one: that one may be in the pits).
            held = [new[a] + MIN_GAP_S for a in order[:pos]
                    if free < new[a] + MIN_GAP_S and times[a][i] - times[d][i] < OVERTAKE_DELTA_S]
            new[d] = max([free, *held])
        clock = new
        for d in clock:
            comp, age = tyre[d]
            pitted = lap in stops[d]
            tyre[d] = (stops[d][lap], fit_age[d][lap]) if pitted else (comp, age + 1)
            rows.append({"lap": lap, "driver": d, "race_time": clock[d], "compound": tyre[d][0],
                         "tyre_age": tyre[d][1], "pitted": pitted})
    df = pd.DataFrame(rows).sort_values(["lap", "race_time"])
    df["position"] = df.groupby("lap").cumcount() + 1
    df["gap_ahead"] = df.groupby("lap")["race_time"].diff()
    return df.reset_index(drop=True)
