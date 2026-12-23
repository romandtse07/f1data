"""
Table-level lineage for the running task, through Airflow's hook lineage collector.

The OpenLineage provider reads the collector when the task ends and lists what was reported
as the task's inputs and outputs. gcloud_lake, gcloud_bronze and gcloud_external_tables report
the lake or bronze table here (identities are f1data.lineage's), all with one REPORTER, so the
collector keeps one entry per table however many files a task moves.

Best effort: a report that fails is logged and skipped, never fails the task.
"""

import logging

from airflow.sdk.lineage import get_hook_lineage_collector

from f1data.lineage import BIGQUERY_NAMESPACE, DatasetId

log = logging.getLogger(__name__)


class TableLineage:
    """What reports the datasets: the collector keys entries by it, so one instance means one entry per table."""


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
    # Runs after the data step succeeded: nothing here may fail the task.
    try:
        uri = asset_uri(name_dataset(*args))
        collector = get_hook_lineage_collector()
        add = collector.add_input_asset if is_input else collector.add_output_asset
        add(context=REPORTER, uri=uri)
    except Exception as e:  # noqa: BLE001 - reporting must never fail the task
        log.warning("lineage: %s%r not reported: %r", name_dataset.__name__, args, e)
