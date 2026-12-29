FROM astrocrpublic.azurecr.io/runtime:3.4-1

# OpenLineage (apache-airflow-providers-openlineage): no backend yet, so each event is appended as
# one JSON line to a file inside the container that runs the task (the scheduler's, locally).
# include/openlineage_transport.py drops them on the unattended VM. Datasets: include/lineage.py.
ENV AIRFLOW__OPENLINEAGE__NAMESPACE=f1data
ENV AIRFLOW__OPENLINEAGE__TRANSPORT='{"type": "include.openlineage_transport.AttendedFileTransport", "log_file_path": "/usr/local/airflow/openlineage_events.jsonl", "append": true}'
