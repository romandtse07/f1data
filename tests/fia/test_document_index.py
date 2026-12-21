import csv
from datetime import datetime
from pathlib import Path

import pytest

from f1data.fia.document_index import (
    CATEGORIES,
    KINDS,
    OFFENCES,
    SCHEMA,
    SESSIONS,
    classify,
    index_lake_name,
    index_rows,
    to_table,
)
from f1data.fia.documents import SEASON_URL, parse_page

FIXTURES = Path(__file__).parent / "fixtures"


# Real titles from the lake (2022-2026), with what they should read as.
@pytest.mark.parametrize("title, kind, car, cars, offence, session", [
    ("Doc 58 - Summons - Car 63 - Leaving the track and gaining an advantage by Car 1",
     "summons", 63, [63, 1], "leaving_track_advantage", None),
    ("DOC 67 - Decision - McLaren Right of Review (Document 62)", "decision", None, [], "right_of_review", None),
    ("Doc 49 - Infringement - Car 10 - Causing a collision with Car 41", "infringement", 10, [10, 41], "collision", None),
    ("Offence - Car 27 - Leaving the Track Multiple Times", "infringement", 27, [27], "track_limits", None),
    ("Infringement- Car 55 - PU Element", "infringement", 55, [55], "components", None),
    ("Doc 14 - Summons - Pit Lane Incident between Cars 81 & 63", "summons", None, [81, 63], "pit_lane", None),
    ("Decision - Car 11 - T2 incident with Cars 27 and 31", "decision", 11, [11, 27, 31], "collision", None),
    ("Doc 57 - Summons - Incident between Car 6 and Car 63", "summons", None, [6, 63], "collision", None),
    ("Doc 51 - Infringement - Car 12 - Failure to follow RD instructions (SCL2 - SCL1)",
     "infringement", 12, [12], "safety_car", None),
    ("Doc 60 - Decision - Car 51 - Alleged failing to follow Race Directors Instructions - Practice Starts",
     "decision", 51, [51], "start", None),
    ("Decision - Car 2 - Failing to set a lap time within 107%", "decision", 2, [2], "qualifying_107", None),
    ("Doc 15 - Infringement - Car 1 - Press Conference Language", "infringement", 1, [1], "conduct", None),
    ("Doc 23 - Infringement \u2013 Car 43 \u2013 Electronic Tyre Returns (Intermediate)",
     "infringement", 43, [43], "tyres", None),
    ("Doc 34 - Infringement - Qualifying Deleted Lap Times - Yellow Flags", "deleted_laps", None, [], None, "Qualifying"),
    ("Doc 27 - Infringement - Sprint Qualifying Deleted Lap Times (Yellow Flags)",
     "deleted_laps", None, [], None, "Sprint Qualifying"),
    ("Doc 24 - Infringement - Free Practice 2 Deleted Lap Times - Double Yellow Flags",
     "deleted_laps", None, [], None, "Practice 2"),
    ("Doc 56 - Provisional Race Classification", "classification", None, [], None, "Race"),
    ("P1 Classification", "classification", None, [], None, "Practice 1"),
    ("Final Sprint Shootout Classification", "classification", None, [], None, "Sprint Qualifying"),
    ("Final Sprint Starting Grid", "starting_grid", None, [], None, "Sprint"),
    ("Doc 48 - Final Starting Grid", "starting_grid", None, [], None, "Race"),
    ("Championship Points after Sprint", "championship_points", None, [], None, "Sprint"),
    ("P1 and P2 scrutineering", "scrutineering", None, [], None, None),
    ("Doc 47 - Parts and Parameters been replaced and or changed during Parc Ferm\u00e9", "parc_ferme", None, [], None, None),
    ("Parc Ferm\u00e9 Issues", "parc_ferme", None, [], None, None),
    ("RNCs used per driver up to now", "components", None, [], None, None),
    ("Post-Race Checks on Car Numbers 16, 63 and 14, Hungarian GP", "post_race_checks", None, [16, 63, 14], None, "Race"),
    ("Skid wear of car numbers 81 and 04", "technical_report", None, [81, 4], None, None),
    ("MGU-K Infringement, Car 30", "technical_report", None, [30], None, None),
    ("Race Director\u2019s Event Notes V2", "event_notes", None, [], None, None),
    ("Race Director's Note - P3 Tyres", "race_director_note", None, [], None, "Practice 3"),
    ("Doc 40 - Decision - Qualifying SC2-SC1 Times", "decision", None, [], "safety_car", "Qualifying"),
    ("Doc 23 - Race Director Notes - SC2 - SC1 Times", "event_notes", None, [], None, None),
    ("Doc 46 - Post-Race Procedure", "procedure", None, [], None, "Race"),
    ("Doc 38 - Covers-On Time", "procedure", None, [], None, None),
    ("Heat Hazard Declaration", "hazard_declaration", None, [], None, None),
    ("Entry List (Corrected)", "entry_list", None, [], None, None),
    ("Doc 1 - Competition Visa", "competition_visa", None, [], None, None),
    ("Driver Oliver Bearman, Car 38", "driver_change", None, [38], None, None),
    ("Postponement of Hearings for Car 11 and Car 43", "hearing", None, [11, 43], None, None),
    ("Information - Aston Martin Protest", "stewards_note", None, [], None, None),
    ("Incident on Race Track during P1", "other", None, [], None, "Practice 1"),
    ("DOC 3 - 2026 Dutch Grand Prix - Power Unit Information", "power_unit_information", None, [], None, None),
])
def test_classify(title, kind, car, cars, offence, session):
    got = classify(title)
    assert (got["kind"], got["car"], got["cars"], got["offence"], got["session"]) == (kind, car, cars, offence, session)
    assert got["category"] == KINDS[kind][0]


def test_classify_number_version_corrected_subject():
    got = classify("Doc 62 - Infringement - Car 1 - Leaving the track and gaining an advantage")
    assert (got["doc_number"], got["subject"], got["version"], got["corrected"]) == (
        62, "Leaving the track and gaining an advantage", None, False)
    got = classify("Doc 31 - Race Director's Competition Notes V2")
    assert (got["doc_number"], got["version"]) == (31, 2)
    assert classify("Summons (Corrected)")["corrected"]
    assert classify("Revised Final Race Classification")["corrected"]
    assert classify("Summons - Car 44 - Alleged red flag infringement")["doc_number"] is None


def test_vocabularies_cover_every_rule():
    from f1data.fia import document_index as m
    assert {k for k, _ in m._KIND_RULES} <= set(KINDS)
    assert {o for o, _ in m._OFFENCE_RULES} <= set(OFFENCES)
    assert {s for s, _ in m._SESSION_RULES} == set(SESSIONS)
    assert {category for category, _ in KINDS.values()} == set(CATEGORIES)


def test_dbt_seed_matches_the_vocabularies():
    seed = Path(__file__).parents[2] / "dbt" / "seeds" / "documents" / "fia_document_codes.csv"
    with seed.open(encoding="utf-8", newline="") as f:
        rows = [(r["field"], r["code"], r["description"]) for r in csv.DictReader(f)]
    assert rows == [
        *(("category", c, d) for c, d in CATEGORIES.items()),
        *(("kind", k, d) for k, (_, d) in KINDS.items()),
        *(("offence", o, d) for o, d in OFFENCES.items()),
    ]


def test_every_title_on_the_saved_page_has_a_kind():
    page = parse_page((FIXTURES / "season-2026-2072.html").read_text(encoding="utf-8"), SEASON_URL)
    assert page.documents
    assert [d.title for d in page.documents if classify(d.title)["kind"] == "other"] == []
    assert all(classify(d.title)["doc_number"] is not None for d in page.documents)


def _meta(title, season=2026, published="2026-12-06T17:45:00+01:00"):
    return {"title": title, "season": str(season), "event": "Abu Dhabi Grand Prix", "published": published,
            "source_url": "https://www.fia.com/system/files/decision-document/x.pdf"}


def test_index_rows_by_season_oldest_first():
    objects = [
        ("fia/documents/year=2026/event=abu_dhabi_grand_prix/b.pdf", _meta("Doc 2 - Timetable V2")),
        ("fia/documents/year=2026/event=abu_dhabi_grand_prix/a.pdf",
         _meta("Doc 1 - Competition Visa", published="2026-12-04T10:00:00+01:00")),
        ("fia/documents/year=2025/event=abu_dhabi_grand_prix/c.pdf", _meta("Entry List", season=2025)),
        ("fia/documents/year=2026/notes.txt", {}),
    ]
    got = index_rows(objects)
    assert sorted(got) == [2025, 2026]
    assert [r["doc_number"] for r in got[2026]] == [1, 2]
    assert got[2026][0]["published"] == datetime.fromisoformat("2026-12-04T10:00:00+01:00")
    table = to_table(got[2026])
    assert table.schema == SCHEMA and table.num_rows == 2
    assert index_lake_name(2026) == "fia/document_index/year=2026/part-0.parquet"


def test_index_rows_refuses_a_pdf_without_metadata():
    with pytest.raises(ValueError, match="fia_documents_download"):
        index_rows([("fia/documents/year=2026/event=x/a.pdf", {"title": "Entry List"})])


def test_index_rows_only_the_seasons_asked_for():
    objects = [
        ("fia/documents/year=2022/event=x/bad.pdf", {"title": "Entry List"}),
        ("fia/documents/year=2026/event=abu_dhabi_grand_prix/a.pdf", _meta("Doc 1 - Competition Visa")),
    ]
    assert list(index_rows(objects, [2026])) == [2026]
