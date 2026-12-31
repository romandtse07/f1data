FROM astrocrpublic.azurecr.io/runtime:3.4-1

# The base image ships the OpenLineage provider. Lineage is OpenMetadata's, from the DAGs' declarations
# (include/lineage.py), so it stays off.
ENV AIRFLOW__OPENLINEAGE__DISABLED=true
