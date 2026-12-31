import numpy as np
import pandas as pd
import pytest

from f1data.strategy import degradation as dg

SLOPE = {(1, "SOFT"): 0.10, (1, "MEDIUM"): 0.06, (1, "HARD"): 0.03,
         (2, "SOFT"): 0.14, (2, "MEDIUM"): 0.08, (2, "HARD"): 0.04}
TEAM_DEV = {"A": -0.02, "B": 0.0, "C": 0.01, "D": 0.03}
TRAFFIC_NEAR = 0.6
COAST = 4.0  # seconds per unit coast_share
FUEL = 0.05
FRESH = -0.3  # first two flying laps on a new set


def synthetic(seed=0, traffic_with_age=False, vary_stops=False):
    """Races with known wear: two events, four teams of two, two or three stints each."""
    rng = np.random.default_rng(seed)
    rows = []
    for event in (1, 2):
        session = event * 100
        for ti, team in enumerate(TEAM_DEV):
            for k in range(2):
                driver = ti * 10 + k
                plan = [("MEDIUM", 20), ("HARD", 30)] if k == 0 else [("SOFT", 12), ("MEDIUM", 18), ("HARD", 20)]
                if vary_stops:  # stops spread over the race, as in real ones
                    a, b = int(rng.integers(8, 26)), int(rng.integers(8, 20))
                    plan = [("MEDIUM", a), ("HARD", 50 - a)] if k == 0 else [("SOFT", b), ("MEDIUM", 25 - b + 10), ("HARD", 15)]
                lap = 1
                for stint, (comp, n) in enumerate(plan, start=1):
                    for age in range(n):
                        lap += 1
                        near = rng.random() < (0.1 + 0.02 * age if traffic_with_age else 0.25)
                        coast = rng.uniform(0.0, 0.05)
                        t = (90 + driver * 0.01 + {"SOFT": -0.8, "MEDIUM": 0, "HARD": 0.5}[comp]
                             + (SLOPE[(event, comp)] + TEAM_DEV[team]) * age + 0.001 * age**2
                             + FRESH * (1 <= age <= 2) - FUEL * lap + TRAFFIC_NEAR * near + COAST * coast + rng.normal(0, 0.05))
                        rows.append(dict(session_key=session, circuit_key=event, driver_number=driver,
                                         team_name=team, stint_number=stint, compound=comp, lap_number=lap,
                                         tyre_age=age, lap_duration=t, is_green=True,
                                         gap_ahead_avg_s=0.5 if near else 5.0, coast_share=coast,
                                         full_throttle_share=0.6, is_in_lap=age == n - 1 and stint < len(plan), rainfall=False,
                                         session_laps=51))
    return pd.DataFrame(rows)


def test_recovers_wear_and_controls():
    f = dg.fit(synthetic(), fuel_s_per_lap=FUEL, team_prior_laps=1, circuit_prior_laps=1)
    ages = np.arange(0, 12)
    for (event, comp), slope in SLOPE.items():
        true = (slope + TEAM_DEV["B"]) * ages + 0.001 * ages**2 + FRESH * ((ages >= 1) & (ages <= 2))
        assert np.abs(f.wear(event, "B", comp, ages) - true).max() < 0.15
    assert f.controls["traffic_near"] == pytest.approx(TRAFFIC_NEAR, abs=0.03)
    assert f.controls["coast_share"] == pytest.approx(COAST, abs=0.5)


def test_team_ranking():
    f = dg.fit(synthetic(), fuel_s_per_lap=FUEL, team_prior_laps=1, circuit_prior_laps=1)
    for comp in dg.COMPOUNDS:
        order = sorted(TEAM_DEV, key=lambda t: f.team_dev[(t, comp)])
        assert order == ["A", "B", "C", "D"]


def test_prior_shrinks_team_deviation():
    loose = dg.fit(synthetic(), fuel_s_per_lap=FUEL, team_prior_laps=1, circuit_prior_laps=1)
    tight = dg.fit(synthetic(), fuel_s_per_lap=FUEL, team_prior_laps=10_000)
    assert abs(tight.team_dev[("D", "HARD")]) < abs(loose.team_dev[("D", "HARD")]) / 3


def test_traffic_that_grows_with_age_biases_the_uncontrolled_fit():
    laps = synthetic(traffic_with_age=True)
    with_ctl = dg.fit(laps, fuel_s_per_lap=FUEL)
    without = dg.fit(laps, fuel_s_per_lap=FUEL, controls=False)
    true = SLOPE[(1, "HARD")]
    assert abs(with_ctl.slope(1, "B", "HARD") - true) < abs(without.slope(1, "B", "HARD") - true)


def test_outliers_dropped():
    laps = synthetic()
    laps.loc[laps.index[::97], "lap_duration"] += 15  # a few laps behind a crash
    f = dg.fit(laps, fuel_s_per_lap=FUEL, team_prior_laps=1, circuit_prior_laps=1)
    assert f.dropped >= len(laps.index[::97])
    assert f.controls["traffic_near"] == pytest.approx(TRAFFIC_NEAR, abs=0.05)


def test_compound_offsets_from_drivers_on_several_compounds():
    f = dg.fit(synthetic(), fuel_s_per_lap=FUEL, team_prior_laps=1, circuit_prior_laps=1)
    assert f.compound_offset[(1, "MEDIUM")] == 0.0
    assert f.compound_offset[(1, "SOFT")] == pytest.approx(-0.8, abs=0.1)
    assert f.compound_offset[(1, "HARD")] == pytest.approx(0.5, abs=0.1)


def test_wear_for_a_compound_not_run_at_the_event_borrows_from_others():
    laps = synthetic()
    laps = laps.loc[~((laps["circuit_key"] == 2) & (laps["compound"] == "SOFT"))]
    f = dg.fit(laps, fuel_s_per_lap=FUEL)
    assert f.slope(2, "B", "SOFT") == pytest.approx(f.slope(1, "B", "SOFT"), abs=1e-9)


def test_max_age_from_how_long_stints_ran():
    f = dg.fit(synthetic(), fuel_s_per_lap=FUEL)
    # Hards run 30 laps (ages 0-29) and 20 (0-19) by four cars each: the 90th percentile end age.
    assert f.max_age[(1, "HARD")] == round(float(np.quantile([29] * 4 + [19] * 4, dg.MAX_AGE_QUANTILE)))
    assert f.max_tyre_age(3, "HARD") == f.max_age[(1, "HARD")]  # a circuit without hards: the median elsewhere


def test_a_compound_barely_run_at_a_circuit_is_pulled_towards_its_usual_wear():
    laps = synthetic()
    # Circuit 2: one car, six laps on softs, wearing faster than anywhere else.
    few = laps.loc[(laps["circuit_key"] == 2) & (laps["compound"] == "SOFT")]
    keep = few.loc[few["driver_number"] == 1].head(6).copy()
    keep["lap_duration"] += np.arange(6) * 0.05
    laps = pd.concat([laps.loc[~laps.index.isin(few.index)], keep])
    shrunk = dg.fit(laps, fuel_s_per_lap=FUEL)
    loose = dg.fit(laps, fuel_s_per_lap=FUEL, circuit_prior_laps=1e-6)
    usual = shrunk.event_slope[(1, "SOFT")]
    assert abs(shrunk.event_slope[(2, "SOFT")] - usual) < abs(loose.event_slope[(2, "SOFT")] - usual) / 2


def test_no_compound_offset_without_cars_that_ran_both():
    laps = synthetic()
    # Circuit 2: the softs were only run by cars that ran nothing else there.
    c2 = laps["circuit_key"] == 2
    soft_cars = laps.loc[c2 & (laps["compound"] == "SOFT"), "driver_number"].unique()
    laps = laps.loc[~(c2 & laps["driver_number"].isin(soft_cars) & (laps["compound"] != "SOFT"))]
    f = dg.fit(laps, fuel_s_per_lap=FUEL)
    assert (2, "SOFT") not in f.compound_offset
    assert (1, "SOFT") in f.compound_offset


def test_max_age_ignores_stints_still_running():
    laps = synthetic()
    live = laps.loc[(laps["circuit_key"] == 1) & (laps["lap_number"] <= 8)].copy()  # race 1 at lap 8
    f = dg.fit(pd.concat([laps.loc[laps["circuit_key"] == 2], live]), fuel_s_per_lap=FUEL)
    assert (1, "MEDIUM") not in f.max_age


def test_fresh_tyre_gain():
    f = dg.fit(synthetic(), fuel_s_per_lap=FUEL, team_prior_laps=1, circuit_prior_laps=1)
    for comp in dg.COMPOUNDS:
        assert f.fresh[comp] == pytest.approx(FRESH, abs=0.05)
    w = f.wear(1, "B", "HARD", [0, 1, 2, 3])
    assert w[1] < w[0] and w[3] > w[2]


def test_max_age_needs_enough_dry_stints():
    laps = synthetic()
    laps.loc[laps["circuit_key"] == 2, "rainfall"] = True
    f = dg.fit(laps, fuel_s_per_lap=FUEL)
    assert all(e == 1 for e, _ in f.max_age)


def test_estimates_the_per_lap_gain_from_the_stints():
    f = dg.fit(synthetic(vary_stops=True), team_prior_laps=1, circuit_prior_laps=1)
    assert f.fuel_s_per_lap == pytest.approx(FUEL, abs=0.005)
    # and the slopes come out right without being told it
    assert f.event_slope[(1, "HARD")] + np.mean([f.team_dev[(t, "HARD")] for t in TEAM_DEV]) == pytest.approx(
        SLOPE[(1, "HARD")] + np.mean(list(TEAM_DEV.values())), abs=0.01)



def practice(seed=1, bias=0.03):
    """Practice long runs: every team on every compound at both circuits, wearing at the race
    rate plus `bias`, 10 laps each, on a lighter, varying fuel load."""
    rng = np.random.default_rng(seed)
    rows = []
    for event in (1, 2):
        for ti, team in enumerate(TEAM_DEV):
            for si, comp in enumerate(dg.COMPOUNDS):
                for age in range(1, 11):
                    t = (85 + {"SOFT": -0.8, "MEDIUM": 0, "HARD": 0.5}[comp]
                         + (SLOPE[(event, comp)] + TEAM_DEV[team] + bias) * age + rng.normal(0, 0.05))
                    rows.append(dict(session_key=event * 100 + 50, circuit_key=event, driver_number=ti * 10,
                                     team_name=team, stint_number=si + 1, compound=comp, lap_number=si * 12 + age,
                                     tyre_age=age, lap_duration=t - FUEL * (si * 12 + age), is_green=True,
                                     gap_ahead_avg_s=np.nan, coast_share=0.025, full_throttle_share=0.6,
                                     is_in_lap=False, session_laps=40, rainfall=False, session_type="Practice"))
    return pd.DataFrame(rows)


def test_practice_long_runs_correct_a_flattering_race_sample():
    race = synthetic(vary_stops=True).assign(session_type="Race")
    # Circuit 2: softs raced by one car only, in a stint where they happened to last well.
    c2soft = (race["circuit_key"] == 2) & (race["compound"] == "SOFT")
    lucky = race.loc[c2soft & (race["driver_number"] == 1)].copy()
    lucky["lap_duration"] -= 0.1 * lucky["tyre_age"]
    race = pd.concat([race.loc[~c2soft], lucky])
    true = SLOPE[(2, "SOFT")] + np.mean(list(TEAM_DEV.values()))
    without = dg.fit(race, circuit_prior_laps=20)
    both = dg.fit(pd.concat([race, practice()]), circuit_prior_laps=20)
    assert both.practice_dev["SOFT"] == pytest.approx(0.03, abs=0.02)
    team_mean = lambda f: np.mean([f.slope(2, t, "SOFT") for t in TEAM_DEV])
    assert abs(team_mean(both) - true) < abs(team_mean(without) - true)
    # Pace, fuel and stint lengths still come from the race.
    assert all(k[0] in (100, 200) for k in both.stint_pace)


def test_long_runs_drop_push_and_cool_laps():
    p = practice()
    p.loc[p["tyre_age"].isin([3, 6]), "lap_duration"] += 8  # cool-down laps
    runs = dg.long_runs(p)
    assert not runs["tyre_age"].isin([3, 6]).any() and len(runs) == len(p) * 8 // 10


def test_max_age_counts_lapped_finishers_but_not_retirements():
    laps = synthetic()
    t0 = pd.Timestamp("2025-03-01", tz="UTC")
    laps["date_start"] = t0 + pd.to_timedelta(laps["lap_number"] * 90.0, unit="s")
    laps = laps.assign(session_laps=51)
    one_stop = laps["driver_number"] % 10 == 0
    # The one-stoppers are lapped: they take the flag on lap 50, just after the leader's last lap starts.
    laps = laps.loc[~(one_stop & (laps["lap_number"] == 51))]
    laps.loc[one_stop, "date_start"] += pd.Timedelta(seconds=80)
    # One of them retires at circuit 1 on lap 40, after a drive-through on lap 35.
    out = (laps["circuit_key"] == 1) & (laps["driver_number"] == 0)
    laps = laps.loc[~(out & (laps["lap_number"] > 40))]
    laps.loc[out & (laps["lap_number"] == 35), "is_in_lap"] = True
    f = dg.fit(laps, fuel_s_per_lap=FUEL)
    assert f.max_age[(1, "HARD")] == round(float(np.quantile([28] * 3 + [19] * 4, dg.MAX_AGE_QUANTILE)))
    assert f.max_age[(2, "HARD")] == round(float(np.quantile([28] * 4 + [19] * 4, dg.MAX_AGE_QUANTILE)))


def test_laps_without_a_circuit_are_left_out():
    laps = synthetic().astype({"circuit_key": "float64"})
    laps.loc[laps.index[:5], "circuit_key"] = np.nan
    f = dg.fit(laps, fuel_s_per_lap=FUEL)
    assert all(isinstance(e, int) for e, _ in f.event_slope)


def test_offsets_where_medium_was_not_raced_are_on_the_medium_scale():
    laps = synthetic()
    laps = laps.loc[~((laps["circuit_key"] == 2) & (laps["compound"] == "MEDIUM"))]
    f = dg.fit(laps, fuel_s_per_lap=FUEL)
    assert (2, "MEDIUM") not in f.compound_offset
    # Synthetic hards are 0.5 s slower than mediums everywhere.
    assert f.compound_offset[(2, "HARD")] == pytest.approx(f.compound_offset[(1, "HARD")], abs=0.15)


def test_fit_without_any_telemetry_leaves_the_control_out():
    f = dg.fit(synthetic().assign(coast_share=np.nan), fuel_s_per_lap=FUEL)
    assert "coast_share" not in f.controls
    assert np.isfinite(list(f.event_slope.values())).all()


def test_stint_pace_and_clipped_wear_add_up_to_the_laps():
    laps = synthetic()
    laps["lap_duration"] -= 0.003 * laps["tyre_age"] ** 2  # wear easing with age: the bend clips to 0
    f = dg.fit(laps, fuel_s_per_lap=FUEL, controls=False)
    assert f.quad["HARD"] == 0.0
    stint = laps.loc[(laps["session_key"] == 100) & (laps["driver_number"] == 10) & (laps["stint_number"] == 2)]
    pace = f.stint_pace[(100, 10, 2)]
    pred = pace + f.wear(1, "B", "HARD", stint["tyre_age"]) - FUEL * stint["lap_number"]
    # Without controls the stint's pace takes in its traffic: only wear and fuel are left to add.
    assert float(np.mean(stint["lap_duration"] - pred)) == pytest.approx(0.0, abs=0.02)


def test_fit_does_not_depend_on_the_index():
    laps = synthetic()
    a = dg.fit(laps, fuel_s_per_lap=FUEL)
    b = dg.fit(pd.concat([laps.iloc[: len(laps) // 2], laps.iloc[len(laps) // 2:].set_axis(range(len(laps) - len(laps) // 2))]),
               fuel_s_per_lap=FUEL)
    assert b.event_slope == pytest.approx(a.event_slope)


def test_sprint_stints_do_not_set_max_age():
    laps = synthetic().assign(session_name="Race")
    sprint = laps.loc[laps["circuit_key"] == 1].copy()
    sprint = sprint.loc[sprint["lap_number"] <= 18].assign(session_key=150, session_name="Sprint", session_laps=18)
    with_sprint = dg.fit(pd.concat([laps, sprint], ignore_index=True), fuel_s_per_lap=FUEL)
    assert with_sprint.max_age == dg.fit(laps, fuel_s_per_lap=FUEL).max_age


def test_qualifying_and_testing_laps_are_not_fitted():
    race = synthetic().assign(session_type="Race", session_name="Race")
    slow = race.assign(lap_duration=race["lap_duration"] + 3 * race["tyre_age"])
    other = [slow.assign(session_key=slow["session_key"] + 1000 * i, session_type=kind, session_name=name)
             for i, (kind, name) in enumerate([("Qualifying", "Qualifying"), ("Practice", "Day 1")], 1)]
    alone, mixed = dg.fit(race), dg.fit(pd.concat([race, *other], ignore_index=True))
    assert mixed.event_slope == pytest.approx(alone.event_slope)
    assert mixed.max_age == alone.max_age
