FROM astrocrpublic.azurecr.io/runtime:3.4-1

# OpenLineage (apache-airflow-providers-openlineage): each event is appended as one JSON line to a
# file inside the container that runs the task (the scheduler's, locally), for debugging; lineage
# reaches OpenMetadata from the DAGs' declarations instead (include/lineage.py, openmetadata/README.md).
# include/openlineage_transport.py drops them on the unattended VM.
ENV AIRFLOW__OPENLINEAGE__NAMESPACE=f1data
ENV AIRFLOW__OPENLINEAGE__TRANSPORT='{"type": "include.openlineage_transport.AttendedFileTransport", "log_file_path": "/usr/local/airflow/openlineage_events.jsonl", "append": true}'
