FROM astrocrpublic.azurecr.io/runtime:3.4-1

# OpenLineage (apache-airflow-providers-openlineage): no backend yet, so each event is appended as
# one JSON line to a file inside the container that runs the task (the scheduler's, locally).
# Datasets are table level (include/lineage.py): the policy drops the per-object ones GCSHook reports.
# The collector cap counts each task's distinct reports, GCSHook's included: raised above the most
# files one task moves, so table-level reports aren't cut off.
ENV AIRFLOW__OPENLINEAGE__NAMESPACE=f1data
ENV AIRFLOW__OPENLINEAGE__TRANSPORT='{"type": "file", "log_file_path": "/usr/local/airflow/openlineage_events.jsonl", "append": true}'
ENV AIRFLOW__OPENLINEAGE__EMISSION_POLICY='[{"scope": {"hook": "airflow.providers.google.cloud.hooks.gcs.GCSHook"}, "controls": {"hook_lineage": false}}]'
ENV AIRFLOW__LINEAGE__MAX_ASSETS_PER_COLLECTOR=100000
