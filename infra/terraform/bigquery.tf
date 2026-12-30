# One dataset per layer. The tables in them are named by what they belong to, so a new source
# or domain needs nothing here:
# - bronze.<source>__<endpoint>: external tables over the raw bucket's Parquet
#   (gs://<bucket>/<source>/<endpoint>/...), created by the f1_bigquery_external_tables DAG (DDL
#   from f1data.external_tables), and the few native tables other DAGs write.
# - silver.<domain>__<model>: the dbt project's models (dbt/), named after their folder.
# - gold.dim_<name>, gold.fact_<name>: the dbt project's star schema for reports, made from silver.
locals {
  bq_location = "us-central1" # same as the raw bucket: external tables must sit with their data
}

resource "google_bigquery_dataset" "layer" {
  for_each = {
    bronze = { managed_by = "airflow", description = "External tables over the raw Parquet lake and native tables, made by Airflow, <source>__<endpoint>" }
    silver = { managed_by = "dbt", description = "Models built by the dbt project in dbt/ from bronze, <domain>__<model>" }
    gold   = { managed_by = "dbt", description = "The star schema reports import, built by dbt from silver, dim_<name> and fact_<name>" }
  }

  dataset_id  = each.key
  description = each.value.description
  location    = local.bq_location # one for all: a query can't span locations

  labels = {
    managed_by = each.value.managed_by
    layer      = each.key
  }

  # Left out, BigQuery makes whoever applies this an owner, and the organisation's policy refuses
  # accounts from outside it. These are the other defaults; project owners still own the dataset.
  dynamic "access" {
    for_each = { OWNER = "projectOwners", WRITER = "projectWriters", READER = "projectReaders" }
    content {
      role          = access.key
      special_group = access.value
    }
  }

  # access only counts at creation: the grants are google_bigquery_dataset_iam_member resources.
  lifecycle {
    ignore_changes = [access]
  }

  depends_on = [google_project_service.apis]
}

# Run the CREATE EXTERNAL TABLE jobs, and later queries
resource "google_project_iam_member" "airflow_bq_job_user" {
  project = var.project_id
  role    = "roles/bigquery.jobUser"
  member  = "serviceAccount:${google_service_account.airflow_service_acct.email}"
}

# Create and replace tables in bronze
resource "google_bigquery_dataset_iam_member" "airflow_bronze" {
  dataset_id = google_bigquery_dataset.layer["bronze"].dataset_id
  role       = "roles/bigquery.dataEditor"
  member     = "serviceAccount:${google_service_account.airflow_service_acct.email}"
}
