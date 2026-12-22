import numpy as np
import pytest

from f1data.strategy.tyres import TyreSet

from f1data.strategy.degradation import DegFit
from f1data.strategy import simulate as sim


def deg(slopes, quad=None, fuel=0.0):
    return DegFit(event_slope={(1, c): s for c, s in slopes.items()}, quad=quad or {}, team_dev={},
                  controls={}, stint_pace={}, compound_offset={}, team_laps={}, resid_sd=0.0,
                  fuel_s_per_lap=fuel)


def car(driver=1, compound="MEDIUM", age=0, race_time=0.0, pace=None, used=(), sets=None):
    return sim.Car(driver=driver, team="T", compound=compound, tyre_age=age, race_time=race_time,
                   pace=pace or {"SOFT": 90.0, "MEDIUM": 90.0, "HARD": 90.0}, compounds_used=frozenset(used),
                   sets=sets)


def state(cars, lap=0, total=50, loss=20.0, rule=True):
    return sim.RaceState(event=1, lap=lap, total_laps=total, pit_loss=loss, cars=tuple(cars), two_compound_rule=rule)


def test_plan_time_matches_lap_by_lap():
    m = sim.Model(deg({"SOFT": 0.1, "MEDIUM": 0.05, "HARD": 0.02}, {"SOFT": 0.002}, fuel=0.05))
    s = state([car(age=3)], lap=10)
    plan = ((25, "SOFT"), (38, "HARD"))
    c = s.cars[0]
    assert sim.plan_time(m, s, c, plan) == pytest.approx(c.race_time + m.lap_times(s, c, plan).sum())


def test_one_stop_at_half_distance_with_equal_compounds():
    # Linear wear, same pace and wear on both compounds: the best single stop splits the race evenly.
    m = sim.Model(deg({"MEDIUM": 0.1, "HARD": 0.1}))
    s = state([car()], total=50, loss=25.0)
    best = sim.best_plans(m, s, 1, max_stops=1, compounds=("MEDIUM", "HARD"))[0]
    assert len(best.plan) == 1
    assert best.plan[0][0] in (24, 25, 26)


def test_heavy_wear_makes_two_stops_pay():
    m = sim.Model(deg({"MEDIUM": 0.4, "HARD": 0.4}))
    s = state([car()], total=60, loss=20.0)
    assert len(sim.best_plans(m, s, 1, compounds=("MEDIUM", "HARD"))[0].plan) == 2


def test_two_compound_rule():
    m = sim.Model(deg({"MEDIUM": 0.0, "HARD": 1.0}))
    s = state([car()], total=30)
    for p in sim.enumerate_plans(s, s.cars[0], compounds=("MEDIUM", "HARD")):
        assert "HARD" in {c for _, c in p}
    # Already run hards: no stop needed.
    s2 = state([car(used=("HARD",))], total=30)
    assert sim.best_plans(m, s2, 1, compounds=("MEDIUM", "HARD"))[0].plan == ()


def test_min_stint_counts_the_current_one_from_its_start():
    s = state([car(age=2)], lap=10, total=50)
    first = min(p[0][0] for p in sim.enumerate_plans(s, s.cars[0], max_stops=1) if p)
    assert first == 10 + sim.MIN_STINT_LAPS - 2


def test_scenario_holds_a_car_that_cannot_pass():
    m = sim.Model(deg({"MEDIUM": 0.0, "HARD": 0.0}))
    slow = car(1, race_time=0.0, pace={"MEDIUM": 90.0, "HARD": 90.0}, used=("HARD",))
    quick = car(2, race_time=0.5, pace={"MEDIUM": 89.7, "HARD": 89.7}, used=("HARD",))
    df = sim.scenario(m, state([slow, quick], total=10), plans={1: (), 2: ()})
    last = df.loc[df["lap"] == 10].set_index("driver")
    assert last.loc[1, "position"] == 1
    assert last.loc[2, "gap_ahead"] == pytest.approx(sim.MIN_GAP_S)


def test_scenario_undercut():
    # Two cars on worn tyres, 1.5 s apart; the one behind stops first and comes out ahead.
    m = sim.Model(deg({"MEDIUM": 0.15, "HARD": 0.02}))
    lead = car(1, age=20, race_time=0.0)
    chase = car(2, age=20, race_time=1.5)
    s = state([lead, chase], lap=20, total=40)
    df = sim.scenario(m, s, plans={1: ((24, "HARD"),), 2: ((21, "HARD"),)})
    after = df.loc[df["lap"] == 26].set_index("driver")
    assert after.loc[2, "position"] == 1


def test_no_set_runs_past_its_max_age():
    d = deg({"MEDIUM": 0.0, "HARD": 0.0})
    d.max_age = {(1, "MEDIUM"): 20, (1, "HARD"): 30}
    m = sim.Model(d)
    s = state([car(age=5)], lap=10, total=50)
    for p in sim.enumerate_plans(s, s.cars[0], compounds=("MEDIUM", "HARD"), deg=d):
        lap, comp, age = s.lap, "MEDIUM", 5
        for end, new in [*p, (50, None)]:
            assert age + end - lap - 1 <= d.max_age[(1, comp)]
            lap, comp, age = end, new, 0
    # Medium already 5 laps old at lap 10: lap 26 runs at age 20, so it comes off by then.
    assert sim.best_plans(m, s, 1, compounds=("MEDIUM", "HARD"))[0].plan[0][0] <= 26



def test_a_set_already_past_its_max_age_can_still_come_off():
    d = deg({"MEDIUM": 0.0, "HARD": 0.0})
    d.max_age = {(1, "MEDIUM"): 15, (1, "HARD"): 40}
    s = state([car(age=21)], lap=18, total=50)
    best = sim.best_plans(sim.Model(d), s, 1, compounds=("MEDIUM", "HARD"))
    assert best and best[0].plan[0][0] == 19


def test_plans_only_use_sets_the_car_has():
    m = sim.Model(deg({"SOFT": 0.1, "MEDIUM": 0.05, "HARD": 0.02}))
    c = car(sets=(TyreSet("HARD", 0), TyreSet("SOFT", 3)))
    s = state([c], total=50)
    for p in sim.enumerate_plans(s, c):
        comps = [x for _, x in p]
        assert comps.count("HARD") <= 1 and comps.count("SOFT") <= 1 and "MEDIUM" not in comps


def test_a_used_set_starts_at_its_age():
    m = sim.Model(deg({"MEDIUM": 0.0, "SOFT": 0.1}))
    new = car(sets=(TyreSet("SOFT", 0),))
    used = car(sets=(TyreSet("SOFT", 4),))
    s_new, s_used = state([new], total=30), state([used], total=30)
    plan = ((15, "SOFT"),)
    # Laps 16-30 on softs aged 4-18 instead of 0-14: 15 laps x 4 more laps x 0.1 s.
    assert sim.plan_time(m, s_used, used, plan) - sim.plan_time(m, s_new, new, plan) == pytest.approx(6.0)
    assert m.lap_times(s_used, used, plan).sum() == pytest.approx(sim.plan_time(m, s_used, used, plan))


def test_freshest_set_first():
    c = car(sets=(TyreSet("SOFT", 5), TyreSet("SOFT", 2), TyreSet("SOFT", 0)))
    assert sim.set_ages(c, ((10, "SOFT"), (20, "SOFT"))) == [0, 2]
    assert sim.set_ages(c, ((10, "HARD"),)) is None


def test_a_car_on_intermediates_has_no_plans_and_stops_a_scenario():
    m = sim.Model(deg({"MEDIUM": 0.05, "HARD": 0.02}))
    s = state([car(), car(driver=2, compound="INTERMEDIATE")], lap=10)
    assert sim.best_plans(m, s, 2) == []
    with pytest.raises(ValueError):
        sim.scenario(m, s)


def test_a_car_without_a_legal_plan_still_stops_in_a_scenario():
    # Inferred sets: softs only, so no plan meets the two-compound rule on the sets it has.
    m = sim.Model(deg({"SOFT": 0.1, "MEDIUM": 0.05, "HARD": 0.02}))
    c = car(compound="SOFT", sets=(TyreSet("SOFT", 0),))
    s = state([c], lap=10, total=50)
    assert sim.best_plans(m, s, 1) == []
    df = sim.scenario(m, s)
    assert df["pitted"].any() and set(df["compound"]) - {"SOFT"}


def test_a_car_is_held_behind_a_slower_car_two_places_up():
    # Order A, B, C. B pits this lap; C is 0.4 s a lap quicker than A, too little to pass it.
    m = sim.Model(deg({"MEDIUM": 0.0, "HARD": 0.0}))
    a = car(driver=1, race_time=0.0, pace={"MEDIUM": 90.0, "HARD": 90.0})
    b = car(driver=2, race_time=0.3, pace={"MEDIUM": 90.0, "HARD": 90.0})
    c = car(driver=3, race_time=0.5, pace={"MEDIUM": 89.6, "HARD": 89.6})
    s = state([a, b, c], lap=10, total=30)
    df = sim.scenario(m, s, plans={1: ((25, "HARD"),), 2: ((11, "HARD"),), 3: ((25, "HARD"),)})
    lap11 = df.loc[df["lap"] == 11].set_index("driver")
    assert lap11.loc[3, "race_time"] >= lap11.loc[1, "race_time"] + sim.MIN_GAP_S - 1e-9


def test_first_stint_length_counts_race_laps_not_the_sets_age():
    s = state([car(compound="SOFT", age=4, used=())], lap=0, total=50)
    c = sim.Car(**{**s.cars[0].__dict__, "stint_laps": 0})
    s = sim.RaceState(event=1, lap=0, total_laps=50, pit_loss=20.0, cars=(c,))
    assert min(p[0][0] for p in sim.enumerate_plans(s, c) if p) == sim.MIN_STINT_LAPS
