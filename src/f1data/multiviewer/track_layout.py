"""Track layouts from MultiViewer's circuits API, which each OpenF1 meeting links to as `circuit_info_url`.

One layout per meeting:

    url = layout_url(meeting)                       # meeting: an OpenF1 meetings record
    layout = get_layout(url)                        # None if MultiViewer has no such circuit
    table = layout_table(meeting, layout)
    name = lake_name(multiviewer.SOURCE, LAYOUT_ENDPOINT, meeting["year"], meeting_key=meeting["meeting_key"])

MultiViewer keeps one reference layout per circuit, usually from an older season
(checked 2026-12-13: older than the meeting for ~115 of 123), whatever year the URL asks
for. `layout_year` records which season it came from.
"""
import json

import pyarrow as pa

from f1data.multiviewer.api import check_url, get_json

LAYOUT_ENDPOINT = "track_layout"

LAYOUT_SCHEMA = pa.schema([
    ("meeting_key", pa.int32()),
    ("circuit_key", pa.int32()),
    # Season the layout was recorded in; usually older than the meeting.
    ("layout_year", pa.int16()),
    ("circuit_info_url", pa.string()),
    # The whole response as JSON (x/y outline, corners, marshal sectors, rotation...); dbt parses it.
    ("payload", pa.string()),
])


def layout_url(meeting: dict) -> str | None:
    """The meeting's circuit_info_url, or None if it has none. ValueError if it isn't MultiViewer's."""
    url = meeting.get("circuit_info_url")
    if not url:
        return None
    try:
        return check_url(url)
    except ValueError as e:
        raise ValueError(f"meeting {meeting.get('meeting_key')}: {e}") from None


def get_layout(url: str) -> dict | None:
    """The layout at a MultiViewer circuits URL; None on its 404 "Circuit not found"."""
    return get_json(url)


def layout_table(meeting: dict, layout: dict) -> pa.Table:
    """One row: the meeting's keys plus the layout as JSON in `payload`."""
    row = {
        "meeting_key": meeting["meeting_key"],
        "circuit_key": layout.get("circuitKey", meeting.get("circuit_key")),
        "layout_year": layout.get("year"),
        "circuit_info_url": meeting.get("circuit_info_url"),
        "payload": json.dumps(layout, separators=(",", ":")),
    }
    return pa.Table.from_pylist([row], schema=LAYOUT_SCHEMA)
