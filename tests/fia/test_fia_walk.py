import importlib.util
import json
from pathlib import Path

import pytest

from f1data.fia.documents import Event

MODULE = Path(__file__).parents[2] / "airflow" / "include" / "fia_walk.py"
S26 = "https://www.fia.com/documents/championships/fia-formula-one-world-championship-14/season/season-2026-2072"
S25 = "https://www.fia.com/documents/championships/fia-formula-one-world-championship-14/season/season-2025-2071"
SEASONS = (S26, S25)
EVENTS = [Event(name, f"{S26}/event/{name.replace(' ', '%20')}") for name in ("Abu Dhabi", "Qatar", "Las Vegas")]


@pytest.fixture(scope="module")
def walk():
    """airflow/include/fia_walk.py, loaded from its file: its pure parts need no Airflow."""
    spec = importlib.util.spec_from_file_location("fia_walk_under_test", MODULE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("value", [None, "", "not json", "[]", '{"season_url": 1}', json.dumps({"x": 1})])
def test_position_starts_over_on_nothing_or_junk(walk, value):
    assert walk.position(value, SEASONS) == walk.Position(S26, None)


def test_position_round_trips(walk):
    pos = walk.Position(S25, "Qatar")
    assert walk.position(walk.value(pos), SEASONS) == pos


def test_position_starts_over_for_a_season_no_longer_walked(walk):
    assert walk.position(walk.value(walk.Position(S25, "Qatar")), (S26,)) == walk.Position(S26, None)


def test_event_to_read(walk):
    assert walk.event_to_read(EVENTS, walk.Position(S26, "Qatar")) == EVENTS[1]
    assert walk.event_to_read(EVENTS, walk.Position(S26, None)) == EVENTS[0]
    # An event that dropped off the dropdown: start the season again rather than guess.
    assert walk.event_to_read(EVENTS, walk.Position(S26, "Gone")) == EVENTS[0]
    with pytest.raises(ValueError, match="no events"):
        walk.event_to_read([], walk.Position(S26, None))


def test_after_goes_event_by_event_then_season_by_season_then_round(walk):
    assert walk.after(walk.Position(S26, "Abu Dhabi"), EVENTS, EVENTS[0], SEASONS) == walk.Position(S26, "Qatar")
    assert walk.after(walk.Position(S26, "Las Vegas"), EVENTS, EVENTS[2], SEASONS) == walk.Position(S25, None)
    assert walk.after(walk.Position(S25, None), EVENTS, EVENTS[2], SEASONS) == walk.Position(S26, None)
    # One season: round again from its first event.
    assert walk.after(walk.Position(S26, "Las Vegas"), EVENTS, EVENTS[2], (S26,)) == walk.Position(S26, None)


def test_walk_covers_the_current_season_then_older_ones_newest_first(walk):
    from f1data.fia.documents import SEASON_URL, page_of

    assert walk.SEASONS[0] == SEASON_URL
    seasons = [page_of(url) for url in walk.SEASONS]
    assert all(event is None for _, event in seasons)
    years = [year for year, _ in seasons]
    assert years == sorted(years, reverse=True) and len(set(years)) == len(years)
