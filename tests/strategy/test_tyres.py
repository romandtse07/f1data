import pandas as pd

from f1data.strategy import tyres
from f1data.strategy.tyres import TyreSet

T0 = pd.Timestamp("2026-06-01", tz="UTC")


def stints(rows):
    """rows: (session, hours after T0, driver, stint, lap_start, lap_end, compound, age0)."""
    df = pd.DataFrame(rows, columns=["session_name", "h", "driver_number", "stint_number", "lap_start", "lap_end",
                                     "compound", "tyre_age_at_start"])
    df["session_start"] = T0 + pd.to_timedelta(df.pop("h"), unit="h")
    df["meeting_key"] = 1
    return df


WEEKEND = stints([
    ("Practice 1", 0, 1, 1, 1, 10, "HARD", 0),     # long run: handed back
    ("Practice 1", 0, 1, 2, 11, 12, "MEDIUM", 0),  # scrubbed: kept
    ("Practice 2", 24, 1, 1, 1, 15, "SOFT", 0),    # handed back
    ("Qualifying", 48, 1, 1, 1, 3, "SOFT", 0),
    ("Qualifying", 48, 1, 2, 4, 6, "SOFT", 0),
    ("Qualifying", 48, 1, 3, 7, 9, "SOFT", 3),     # the first quali set again
    ("Race", 72, 1, 1, 1, 20, "SOFT", 3),          # starts on a used quali soft (age 3)
    ("Race", 72, 1, 2, 21, 50, "HARD", 0),
])


def test_sets_at_the_start_of_the_race():
    sets = tyres.weekend_inventory(WEEKEND, 1, 1).race_sets()
    new = [s.compound for s in sets if s.age == 0]
    assert new.count("SOFT") == 8 - 3 and new.count("MEDIUM") == 3 - 1 and new.count("HARD") == 2 - 1
    used = sorted((s.compound, s.age) for s in sets if s.age > 0)
    assert used == [("MEDIUM", 2), ("SOFT", 3), ("SOFT", 6)]


def test_sets_left_during_the_race():
    after_start = tyres.race_inventory(WEEKEND, 1, 1, lap=10)
    assert TyreSet("SOFT", 3) not in after_start  # on the car
    assert sum(s.compound == "HARD" and s.age == 0 for s in after_start) == 1
    after_stop = tyres.race_inventory(WEEKEND, 1, 1, lap=20)  # stopped on lap 20 for the new hard
    assert sum(s.compound == "HARD" and s.age == 0 for s in after_stop) == 0


def test_sprint_weekend_allocation():
    w = pd.concat([WEEKEND, stints([("Sprint", 60, 1, 1, 1, 20, "MEDIUM", 0)])])
    sets = tyres.weekend_inventory(w, 1, 1).race_sets()
    assert sum(s.compound == "MEDIUM" and s.age == 0 for s in sets) == 4 - 2


def test_a_stint_without_a_tyre_age_counts_as_a_new_set():
    w = WEEKEND.astype({"tyre_age_at_start": "Float64"})
    w.loc[(w["session_name"] == "Race") & (w["stint_number"] == 2), "tyre_age_at_start"] = pd.NA
    after_stop = tyres.race_inventory(w, 1, 1, lap=20)
    assert sum(s.compound == "HARD" and s.age == 0 for s in after_stop) == 0


def test_sets_during_a_sprint():
    w = pd.concat([WEEKEND, stints([("Sprint Qualifying", 30, 1, 1, 1, 3, "MEDIUM", 0),
                                    ("Sprint", 60, 1, 1, 1, 10, "MEDIUM", 0),
                                    ("Sprint", 60, 1, 2, 11, 20, "SOFT", 0)])])
    during = tyres.race_inventory(w, 1, 1, lap=5, session="Sprint")
    # On a new medium (P1 and sprint quali used one each); the soft fitted on lap 10 is still new.
    assert sum(s.compound == "MEDIUM" and s.age == 0 for s in during) == 4 - 1 - 1 - 1
    assert sum(s.compound == "SOFT" and s.age == 0 for s in during) == 6 - 3  # P2 and two quali sets


def test_sets_before_the_race_has_any_stints():
    early = WEEKEND.loc[WEEKEND["session_name"] != "Race"]
    key = lambda s: (s.compound, s.age)
    assert sorted(tyres.race_inventory(early, 1, 1, lap=0), key=key) == sorted(tyres.weekend_inventory(WEEKEND, 1, 1).race_sets(), key=key)


def test_sprint_allocation_before_the_sprint_has_stints():
    w = pd.concat([WEEKEND, stints([("Sprint Qualifying", 30, 1, 1, 1, 3, "MEDIUM", 0)])])
    sets = tyres.race_inventory(w, 1, 1, lap=0, session="Sprint")
    assert sum(s.compound == "SOFT" and s.age == 0 for s in sets) == 6 - 3
