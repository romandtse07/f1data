# Bronze: external tables over the raw bucket's Parquet, one per OpenF1 endpoint.
# The tables themselves are created by the f1_bigquery_external_tables DAG
# (DDL from f1data.external_tables), not here.
resource "google_bigquery_dataset" "bronze" {
  dataset_id  = "airflow_bronze"
  description = "External tables over the raw OpenF1 Parquet lake, created by the Airflow f1_bigquery_external_tables DAG"
  location    = "us-central1" # same as the raw bucket: external tables must sit with their data

  labels = {
    managed_by = "airflow"
    layer      = "bronze"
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
resource "google_bigquery_dataset_iam_member" "airflow_bronze_editor" {
  dataset_id = google_bigquery_dataset.bronze.dataset_id
  role       = "roles/bigquery.dataEditor"
  member     = "serviceAccount:${google_service_account.airflow_service_acct.email}"
}
