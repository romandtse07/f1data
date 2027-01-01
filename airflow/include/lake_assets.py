"""Assets the extract DAGs publish when they write to the lake.

Downstream DAGs (BigQuery external tables now, maybe MotherDuck later) schedule on
these instead of being wired into the extracts. Each event's extra lists the
lake tables ("openf1/laps") that got files, so a consumer only has to look at what changed.
"""

from collections.abc import Iterable

from airflow.sdk import Asset
from airflow.sdk.exceptions import AirflowSkipException

from f1data.lake import lake_table_of

OPENF1_LAKE_DIMS = Asset(name="openf1_lake_dims")
OPENF1_LAKE_FACTS = Asset(name="openf1_lake_facts")
# Narrower than OPENF1_LAKE_DIMS: only dim runs that wrote meetings files, for consumers of the meeting list.
OPENF1_LAKE_MEETINGS = Asset(name="openf1_lake_meetings")
# MultiViewer (not OpenF1) track layouts, one file per meeting.
MULTIVIEWER_LAKE_TRACK_LAYOUT = Asset(name="multiviewer_lake_track_layout")
# Layouts we draw from telemetry for circuits MultiViewer has none for, one file per meeting.
TRACK_LAKE_DRAWN_LAYOUT = Asset(name="track_lake_drawn_layout")
# bronze.track__segments and .track__centerline, rebuilt together from the layouts (native tables, not lake).
TRACK_SEGMENTS = Asset(name="track_segments")
# Centerlines built from a session's OpenF1 positions (a race's where it can be), one per circuit, MultiViewer layout and season.
TRACK_LAKE_OUTLINE = Asset(name="track_lake_outline")
# The pit lane beside each outline, from a session's pit visits.
TRACK_LAKE_PIT_LANE = Asset(name="track_lake_pit_lane")
# Boundary passes per session, from OpenF1 telemetry placed on the MultiViewer centerline.
TRACK_LAKE_CROSSINGS = Asset(name="track_lake_crossings")
# FIA regulation PDFs, as published (files, not a lake table): a new one can be read into provisions.
FIA_REGULATIONS = Asset(name="fia_regulations")
# One provisions file per regulation PDF (f1data.fia.articles).
FIA_LAKE_REGULATION_PROVISIONS = Asset(name="fia_lake_regulation_provisions")
# FIA season document PDFs, as published (files, not a lake table): the index lists them.
FIA_DOCUMENTS = Asset(name="fia_documents")
# The season documents classified from their titles, one file per season (f1data.fia.document_index).
FIA_LAKE_DOCUMENT_INDEX = Asset(name="fia_lake_document_index")
# What each stewards' decision decided, one file per decision PDF (f1data.fia.decisions).
FIA_LAKE_DECISIONS = Asset(name="fia_lake_decisions")
# Formula1.com race reports, as published (files, not a lake table): a new one can be read for retirements.
FORMULA1_RACE_REPORTS = Asset(name="formula1_race_reports")
# Who retired and why, one file per race report (f1data.formula1.retirements).
FORMULA1_LAKE_RETIREMENTS = Asset(name="formula1_lake_retirements")
# Jolpica (not OpenF1) season history: races, results, qualifying, sprint, final standings.
JOLPICA_LAKE_HISTORY = Asset(name="jolpica_lake_history")


def publish_lake_update(asset: Asset, uploads: Iterable[Iterable[str]], outlet_events) -> list[str]:
    """Record which lake tables ("openf1/laps") got files on the asset event; return them.

    uploads is the extract tasks' return values: each a list of gs://bucket/endpoint/... URIs.
    Skips (so no event is emitted) when the run wrote nothing.
    """
    # gs://bucket/<lake_name>: drop the scheme and bucket, f1data reads the rest.
    tables = sorted({lake_table_of(uri.split("/", 3)[3]) for batch in uploads for uri in batch or []})
    if not tables:
        raise AirflowSkipException("no lake files written, nothing to publish")
    outlet_events[asset].extra = {"tables": tables}
    return tables


def tables_from_events(triggering_asset_events) -> list[str]:
    """Union of the lake tables listed on the asset events that triggered this run."""
    found = {
        table
        for events in (triggering_asset_events or {}).values()
        for event in events
        for table in (event.extra or {}).get("tables", [])
    }
    return sorted(found)
