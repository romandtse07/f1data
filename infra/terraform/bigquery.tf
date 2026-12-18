# Bronze: one dataset per lake source, bronze_<source>, holding external tables over
# that source's Parquet in the raw bucket (gs://<bucket>/<source>/<endpoint>/...).
# The tables themselves are created by the f1_bigquery_external_tables DAG
# (DDL from f1data.external_tables), not here.
# Keep this list in step with f1data.external_tables.LAKE_SOURCES.
locals {
  lake_sources = toset(["openf1", "multiviewer", "jolpica", "fia"])
  bq_location  = "us-central1" # same as the raw bucket: external tables must sit with their data
}

resource "google_bigquery_dataset" "bronze" {
  for_each = local.lake_sources

  dataset_id  = "bronze_${each.key}"
  description = "External tables over the raw ${each.key} Parquet lake, created by the Airflow f1_bigquery_external_tables DAG"
  location    = local.bq_location

  labels = {
    managed_by = "airflow"
    layer      = "bronze"
    source     = each.key
  }

  depends_on = [google_project_service.apis]
}

# Run the CREATE EXTERNAL TABLE jobs, and later queries
resource "google_project_iam_member" "airflow_bq_job_user" {
  project = var.project_id
  role    = "roles/bigquery.jobUser"
  member  = "serviceAccount:${google_service_account.airflow_service_acct.email}"
}

# Create and replace tables in each bronze dataset
resource "google_bigquery_dataset_iam_member" "airflow_bronze_editor" {
  for_each = google_bigquery_dataset.bronze

  dataset_id = each.value.dataset_id
  role       = "roles/bigquery.dataEditor"
  member     = "serviceAccount:${google_service_account.airflow_service_acct.email}"
}

# Silver: the dbt project's models (dbt/), built from the bronze datasets, one dataset per
# subject area (silver_<domain>), not per source. dbt routes each model folder to its domain
# (+schema in dbt/dbt_project.yml); it can't create datasets, so a new domain is added here.
locals {
  silver_domains = toset(["staging", "track_position", "race_control"])
}

resource "google_bigquery_dataset" "silver_domain" {
  for_each = local.silver_domains

  dataset_id  = "silver_${each.key}"
  description = "${each.key} models built by the dbt project in dbt/ from the bronze datasets"
  location    = local.bq_location # with bronze: a query can't span locations

  labels = {
    managed_by = "dbt"
    layer      = "silver"
    domain     = each.key
  }

  depends_on = [google_project_service.apis]
}

# Retired by silver_domain: removed once its tables are rebuilt in the domains and dropped.
resource "google_bigquery_dataset" "silver" {
  dataset_id  = "silver"
  description = "Models and functions built by the dbt project in dbt/ from the bronze datasets"
  location    = local.bq_location # with bronze: a query can't span locations

  labels = {
    managed_by = "dbt"
    layer      = "silver"
  }

  depends_on = [google_project_service.apis]
}
