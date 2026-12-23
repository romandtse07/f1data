"""
Table-level lineage for the running task, through Airflow's hook lineage collector.

The OpenLineage provider reads the collector when the task ends and lists what was reported
as the task's inputs and outputs. The GCS hook reports every object it moves, and the local
temp file, which is too fine to trace: the emission policy in airflow/Dockerfile drops what
GCSHook reports, and gcloud_lake, gcloud_bronze and gcloud_external_tables report the lake
or bronze table here instead. Identities are f1data.lineage's.

Best effort: a dataset that can't be named is logged and skipped, never fails the task.
"""

import logging

from airflow.sdk.lineage import get_hook_lineage_collector

from f1data.lineage import BIGQUERY_NAMESPACE, DatasetId

log = logging.getLogger(__name__)


class TableLineage:
    """What reports the datasets; an emission policy rule's "hook" scope names it by class."""


REPORTER = TableLineage()


def asset_uri(dataset: DatasetId) -> str:
    """The Airflow asset URI the Google provider translates back to this OpenLineage dataset."""
    if dataset.namespace == BIGQUERY_NAMESPACE:
        project, bq_dataset, table = dataset.name.rsplit(".", 2)
        return f"bigquery://{project}/{bq_dataset}/{table}"
    return f"{dataset.namespace}/{dataset.name}"


def report_input(name_dataset, *args) -> None:
    """Report f1data.lineage's `name_dataset(*args)` as an input of the running task."""
    _report(True, name_dataset, args)


def report_output(name_dataset, *args) -> None:
    """Report f1data.lineage's `name_dataset(*args)` as an output of the running task."""
    _report(False, name_dataset, args)


def _report(is_input: bool, name_dataset, args: tuple) -> None:
    try:
        uri = asset_uri(name_dataset(*args))
    except ValueError as e:
        log.warning("lineage: no dataset for %s%r, not reported: %s", name_dataset.__name__, args, e)
        return
    collector = get_hook_lineage_collector()
    add = collector.add_input_asset if is_input else collector.add_output_asset
    add(context=REPORTER, uri=uri)
