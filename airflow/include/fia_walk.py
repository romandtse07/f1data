"""
Where the scheduled FIA documents runs are in their walk through the seasons' events.

A scheduled run of fia_documents_download reads one event's page and downloads what's missing
from it, up to the run's cap. Once a run has taken the rest of an event's missing documents, the
walk moves on to the next event in the season page's dropdown, in its order (alphabetical on
2026-12-17), then to the next season in SEASONS. After the last one it starts over from the first,
so each event, the latest included, is checked again for new documents every time round. The place is kept in the Airflow Variable `fia_documents_walk`;
delete it to start over.

Documents that fail to download after the walk has moved on are picked up the next time round.

Airflow is imported only where it's used, so the pure parts can be tested without it.
"""

import json
from dataclasses import asdict, dataclass

from f1data.fia.documents import SEASON_URL, Event

# The season pages the walk covers, in order. To walk an older season too, add its page URL
# (the season dropdown on fia.com links them; their ids can't be derived from the year).
_F1 = "https://www.fia.com/documents/championships/fia-formula-one-world-championship-14/season"
SEASONS: tuple[str, ...] = (
    SEASON_URL,
    f"{_F1}/season-2025-2071",
    f"{_F1}/season-2024-2043",
    f"{_F1}/season-2023-2042",
    f"{_F1}/season-2022-2005",
)
VARIABLE = "fia_documents_walk"


@dataclass(frozen=True)
class Position:
    season_url: str
    event: str | None  # the event to read next, by its dropdown name; None for the season's first


def position(value: str | None, seasons: tuple[str, ...] = SEASONS) -> Position:
    """The walk's place, from what the Variable holds; the start for nothing, junk, or a season no longer walked."""
    try:
        pos = Position(**json.loads(value))
    except (TypeError, ValueError):
        return Position(seasons[0], None)
    return pos if pos.season_url in seasons else Position(seasons[0], None)


def event_to_read(events: list[Event], pos: Position) -> Event:
    """The event at the walk's place; the season's first if its event isn't listed (any more)."""
    if not events:
        raise ValueError(f"no events listed on {pos.season_url}")
    return next((e for e in events if e.name == pos.event), events[0])


def after(pos: Position, events: list[Event], event: Event, seasons: tuple[str, ...] = SEASONS) -> Position:
    """The place after `event`: the next event in the dropdown, else the next season's first, else the start."""
    i = events.index(event)
    if i + 1 < len(events):
        return Position(pos.season_url, events[i + 1].name)
    s = seasons.index(pos.season_url)
    return Position(seasons[(s + 1) % len(seasons)], None)


def value(pos: Position) -> str:
    """What the Variable holds for this place."""
    return json.dumps(asdict(pos))


def read() -> Position:
    from airflow.sdk import Variable

    return position(Variable.get(VARIABLE, default=None))


def write(pos: Position) -> None:
    from airflow.sdk import Variable

    Variable.set(VARIABLE, value(pos), description="Where the scheduled FIA documents runs are (include/fia_walk.py)")
