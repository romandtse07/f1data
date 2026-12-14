"""Assets the extract DAGs publish when they write to the lake.

Downstream DAGs (BigQuery external tables now, maybe MotherDuck later) schedule on
these instead of being wired into the extracts. Each event's extra lists the
endpoints that got files, so a consumer only has to look at what changed.
"""

from collections.abc import Iterable

from airflow.sdk import Asset
from airflow.sdk.exceptions import AirflowSkipException

from f1data.lake import lake_endpoint

OPENF1_LAKE_DIMS = Asset(name="openf1_lake_dims")
OPENF1_LAKE_FACTS = Asset(name="openf1_lake_facts")


def publish_lake_update(asset: Asset, uploads: Iterable[Iterable[str]], outlet_events) -> list[str]:
    """Record which endpoints got files on the asset event; return them.

    uploads is the extract tasks' return values: each a list of gs://bucket/endpoint/... URIs.
    Skips (so no event is emitted) when the run wrote nothing.
    """
    # gs://bucket/<lake_name>: drop the scheme and bucket, f1data reads the rest.
    endpoints = sorted({lake_endpoint(uri.split("/", 3)[3]) for batch in uploads for uri in batch or []})
    if not endpoints:
        raise AirflowSkipException("no lake files written, nothing to publish")
    outlet_events[asset].extra = {"endpoints": endpoints}
    return endpoints


def endpoints_from_events(triggering_asset_events) -> list[str]:
    """Union of the endpoints listed on the asset events that triggered this run."""
    found = {
        endpoint
        for events in (triggering_asset_events or {}).values()
        for event in events
        for endpoint in (event.extra or {}).get("endpoints", [])
    }
    return sorted(found)
