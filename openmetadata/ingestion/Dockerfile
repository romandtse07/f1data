# The Airflow pipeline connector (workflows/airflow.yaml) reads the serialized DAGs through the
# Airflow package, which doesn't run on Windows, so this one workflow runs here instead of .venv-om.
# The airflow extra pins the same apache-airflow as airflow/Dockerfile's runtime (3.4.0 for 2.1.2.0);
# move the pin here with requirements-om.txt and docker-compose.yml's server image.
FROM python:3.11-slim
RUN pip install --no-cache-dir "openmetadata-ingestion[airflow,postgres]==2.1.2.0"
WORKDIR /om
ENTRYPOINT ["metadata"]
