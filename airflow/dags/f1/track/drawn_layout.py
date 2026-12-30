"""
## Drawn track layouts

For circuits MultiViewer has no layout for, draws one from a race's OpenF1 positions and the
corners kept by hand in f1data/track/drawn_corners.csv (f1data.track.drawn_layout),
and writes it with the same columns as MultiViewer's: track/drawn_layout/year=YYYY/meeting_key=N/part-0.parquet
(bronze.track__drawn_layout in BigQuery).
Its payload says `source: f1data telemetry`; the file's metadata says the session drawn from and
a fingerprint of the corners. track_segments reads both tables, so from there
it is treated like any layout.

A meeting is drawn when its circuit has corners in the file, MultiViewer has no layout for it, and
its drawn one is missing or out of date: drawn from another race than it would be now, or from
other corners. Once MultiViewer has a layout, track_segments uses that and the drawn one is left
as is. Drawn from the meeting's own race, else the
latest earlier race at the circuit; a meeting with neither waits.
- `meeting_keys`: draw these meetings again even if up to date

Runs after any f1_fact_extract run that wrote files (a race's positions) and any f1_dim_extract
run that wrote meetings, and by hand. Publishes track_lake_drawn_layout when it writes files.
"""

import hashlib
import json

from airflow.sdk import Param, dag, get_current_context, task
from airflow.sdk.exceptions import AirflowFailException
from include.lineage import Bronze, Lake, declare, flow
from include.gcloud_bronze import bronze_column, bronze_rows, bronze_table
from include.gcloud_lake import (
    lake_files,
    lake_files_metadata,
    read_lake_file,
    write_and_upload,
)
from include.lake_assets import (
    OPENF1_LAKE_FACTS,
    OPENF1_LAKE_MEETINGS,
    TRACK_LAKE_DRAWN_LAYOUT,
    publish_lake_update,
)

from f1data import multiviewer, track
from f1data.lake import lake_name, lake_table, partition_values
from f1data.multiviewer.track_layout import LAYOUT_ENDPOINT, layout_table
from f1data.openf1 import SOURCE as OPENF1
from f1data.openf1.extract import PAYLOAD_COLUMN, dim_records
from f1data.track.drawn_layout import (
    DRAWN_LAYOUT_ENDPOINT,
    DRAWN_SOURCE,
    corners_for,
    drawn_corners,
    drawn_layout,
)

_LOCATION_COLUMNS = ["date", "driver_number", "x", "y"]
_RACE = "Race"


def _corners_key(corners: list[dict]) -> str:
    """A fingerprint of one circuit's hand-kept corners: a drawn file with another is redrawn."""
    rows = sorted((c["layout_year"], c["corner_number"], c["corner_letter"] or "", c["x_m"], c["y_m"]) for c in corners)
    return hashlib.sha256(json.dumps(rows).encode()).hexdigest()[:16]


def _metadata(session_key: int, corners: list[dict]) -> dict[str, str]:
    return {"source": DRAWN_SOURCE, "session_key": str(session_key), "corners": _corners_key(corners)}


@task(**declare(checks=[
    Bronze(OPENF1, "meetings"), Bronze(OPENF1, "sessions"), Lake(lake_table(OPENF1, "location")),
    Lake(lake_table(multiviewer.SOURCE, LAYOUT_ENDPOINT)), Lake(lake_table(track.SOURCE, DRAWN_LAYOUT_ENDPOINT)),
]))
def select_drawings(params=None):
    corners = drawn_corners()
    meetings = [m for m in dim_records(bronze_column(OPENF1, "meetings", PAYLOAD_COLUMN)) if m.get("circuit_key") in corners]
    location = {partition_values(n).get("session_key") for n in lake_files(lake_table(OPENF1, "location"))}
    races = []
    for r in bronze_rows(OPENF1, "sessions", ["session_key", "meeting_key", "year", "payload"]):
        payload = json.loads(r["payload"]) if isinstance(r["payload"], str) else r["payload"]
        if payload.get("session_name") == _RACE and r["session_key"] in location:
            races.append({"session_key": r["session_key"], "meeting_key": r["meeting_key"], "year": r["year"],
                          "circuit_key": payload.get("circuit_key"), "date_start": payload.get("date_start") or ""})
    official = {partition_values(n).get("meeting_key") for n in lake_files(lake_table(multiviewer.SOURCE, LAYOUT_ENDPOINT))}
    drawn = {partition_values(n).get("meeting_key"): m
             for n, m in lake_files_metadata(lake_table(track.SOURCE, DRAWN_LAYOUT_ENDPOINT)).items()}
    forced = {int(k) for k in params["meeting_keys"] or []}
    unknown = forced - {m["meeting_key"] for m in meetings}
    if unknown:
        raise AirflowFailException(f"meeting_keys whose circuit has no drawn corners: {sorted(unknown)}")

    todo = []
    for m in meetings:
        key, circuit = m["meeting_key"], m["circuit_key"]
        own = [r for r in races if r["meeting_key"] == key]
        earlier = [r for r in races if r["circuit_key"] == circuit and r["date_start"] < (m.get("date_start") or "")]
        source = (own or sorted(earlier, key=lambda r: r["date_start"])[-1:] or [None])[0]
        if source is None:
            print(f"meeting {key} (circuit {circuit}): no race with positions to draw from yet")
            continue
        if key in official:
            continue  # MultiViewer has its own
        want = _metadata(source["session_key"], corners_for(corners[circuit], m["year"]))
        if drawn.get(key) == want and key not in forced:
            continue
        todo.append({"meeting_key": key, "year": m["year"], "circuit_key": circuit,
                     "session_key": source["session_key"], "session_year": source["year"]})
    print(f"{len(meetings)} meetings at circuits with drawn corners, {len(todo)} to draw")
    return todo


@task(map_index_template="{{ label }}", max_active_tis_per_dag=2, **declare(
    flow(DRAWN_LAYOUT_ENDPOINT, [Lake(lake_table(OPENF1, "location")), Bronze(OPENF1, "laps")],
         [Lake(lake_table(track.SOURCE, DRAWN_LAYOUT_ENDPOINT))]),
    inlets=[OPENF1_LAKE_FACTS, OPENF1_LAKE_MEETINGS],
))
def draw(meeting):
    key, circuit, session = meeting["meeting_key"], meeting["circuit_key"], meeting["session_key"]
    get_current_context()["label"] = f"{meeting['year']} meeting {key} from session {session}"
    location = read_lake_file(lake_name(OPENF1, "location", meeting["session_year"], session_key=session), _LOCATION_COLUMNS)
    laps = dim_records(bronze_table(OPENF1, "laps", [PAYLOAD_COLUMN], session_key=session)[PAYLOAD_COLUMN].to_pylist())
    corners = corners_for(drawn_corners()[circuit], meeting["year"])
    layout = drawn_layout(location, laps, corners, session_key=session, circuit_key=circuit)
    print(f"meeting {key}: {len(layout['x'])} points, {len(layout['corners'])} corners, layout_year {layout['year']}")
    table = layout_table({"meeting_key": key, "circuit_key": circuit}, layout)
    name = lake_name(track.SOURCE, DRAWN_LAYOUT_ENDPOINT, meeting["year"], meeting_key=key)
    return [write_and_upload(table, name, metadata=_metadata(session, corners))]


# all_done: publish what did upload even if some meetings failed.
@task(outlets=[TRACK_LAKE_DRAWN_LAYOUT], trigger_rule="all_done")
def publish_lake_update_task(uploads, outlet_events=None):
    return publish_lake_update(TRACK_LAKE_DRAWN_LAYOUT, uploads, outlet_events)


@task
def all_drawn(uploads):
    """Upstream-fails when any meeting did, so the run still shows failed after publish succeeds."""


@dag(
    doc_md=__doc__,
    dag_id="track_drawn_layout",
    schedule=OPENF1_LAKE_FACTS | OPENF1_LAKE_MEETINGS,
    default_args={"retries": 2},
    tags=["f1", "track"],
    max_active_runs=1,
    params={
        "meeting_keys": Param(None, type=["array", "null"], description="Draw these meetings again even if up to date"),
    },
)
def track_drawn_layout():
    uploads = draw.expand(meeting=select_drawings())
    publish_lake_update_task(uploads)
    all_drawn(uploads)


track_drawn_layout()
