import pandas as pd

from f1data.strategy import replay


def stops(rows):
    return pd.DataFrame(rows, columns=["session_key", "circuit_key", "in_lap", "loss_s", "under_neutralisation"])


def test_pit_loss_from_the_race_once_it_has_enough_stops():
    p = stops([(2, 7, lap, 20.0 + lap / 100, False) for lap in range(10, 16)] + [(2, 7, 12, 5.0, True)])
    assert 20.0 < replay.pit_loss_for(p, 2, 20) < 20.2


def test_pit_loss_falls_back_to_the_circuits_past_races():
    p = stops([(1, 7, lap, 24.0, False) for lap in range(10, 20)] + [(2, 7, 3, 60.0, False)])
    assert replay.pit_loss_for(p, 2, 18) == 24.0


def test_pit_loss_default_with_no_history():
    assert replay.pit_loss_for(stops([(2, 7, 3, 60.0, False)]), 2, 18) == replay.DEFAULT_PIT_LOSS_S


def test_laps_until_leaves_out_later_races():
    t0 = pd.Timestamp("2025-03-01", tz="UTC")
    laps = pd.DataFrame({
        "session_key": [1, 2, 2, 3],
        "lap_number": [5, 5, 15, 5],
        "date_start": [t0, t0 + pd.Timedelta(days=7), t0 + pd.Timedelta(days=7, hours=1), t0 + pd.Timedelta(days=14)],
    })
    kept = replay.laps_until(laps, 2, 10)
    assert list(zip(kept["session_key"], kept["lap_number"])) == [(1, 5), (2, 5)]


def test_pit_loss_from_the_circuit_before_the_race_has_any_stops():
    p = stops([(1, 7, lap, 24.0, False) for lap in range(10, 20)])
    assert replay.pit_loss_for(p, 2, 5, circuit_key=7) == 24.0


def test_pace_ignores_stints_not_yet_run():
    from f1data.strategy.degradation import DegFit
    d = DegFit(event_slope={(7, "MEDIUM"): 0.05}, quad={}, team_dev={}, controls={}, resid_sd=0.0, fuel_s_per_lap=0.0, team_laps={},
               stint_pace={(2, 1, 1): 90.0, (2, 1, 2): 95.0},
               compound_offset={(7, "MEDIUM"): 0.0, (7, "HARD"): 0.5})
    rows = pd.DataFrame({"stint_number": [1, 1], "compound": ["MEDIUM", "MEDIUM"]})
    assert replay._pace(d, 7, 2, 1, rows, "MEDIUM")["MEDIUM"] == 90.0


def test_pace_only_for_compounds_the_fit_has_wear_for():
    from f1data.strategy.degradation import DegFit
    d = DegFit(event_slope={(7, "MEDIUM"): 0.05, (7, "SOFT"): 0.1}, quad={}, team_dev={}, controls={}, resid_sd=0.0,
               fuel_s_per_lap=0.0, team_laps={}, stint_pace={(2, 1, 1): 90.0}, compound_offset={(7, "MEDIUM"): 0.0})
    rows = pd.DataFrame({"stint_number": [1], "compound": ["MEDIUM"]})
    assert set(replay._pace(d, 7, 2, 1, rows, "MEDIUM")) == {"MEDIUM", "SOFT"}


def test_pit_loss_leaves_out_a_stop_whose_out_lap_is_still_to_come():
    p = stops([(2, 7, lap, 20.0, False) for lap in range(10, 15)] + [(2, 7, 15, 40.0, False)])
    assert replay.pit_loss_for(p, 2, 15) == 20.0


def test_pace_without_a_fitted_stint_puts_the_field_on_the_medium_scale():
    from f1data.strategy.degradation import DegFit
    d = DegFit(event_slope={(7, "MEDIUM"): 0.05, (7, "SOFT"): 0.1}, quad={}, team_dev={}, controls={},
               resid_sd=0.0, fuel_s_per_lap=0.0, team_laps={},
               stint_pace={(2, 5, 1): 89.4, (2, 6, 1): 89.4, (2, 7, 1): 90.0},
               stint_compound={(2, 5, 1): "SOFT", (2, 6, 1): "SOFT", (2, 7, 1): "MEDIUM"},
               compound_offset={(7, "MEDIUM"): 0.0, (7, "SOFT"): -0.6})
    rows = pd.DataFrame({"stint_number": [1], "compound": ["MEDIUM"]})
    pace = replay._pace(d, 7, 2, 1, rows, "MEDIUM")
    assert pace["MEDIUM"] == 90.0 and pace["SOFT"] == 89.4
