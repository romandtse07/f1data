# dbt's own identity: reads bronze and the lake files under it, writes only to the silver datasets.
resource "google_service_account" "dbt_service_acct" {
  account_id   = "dbt-runner"
  display_name = "dbt"
  depends_on   = [google_project_service.apis]
}

# Run query jobs
resource "google_project_iam_member" "dbt_bq_job_user" {
  project = var.project_id
  role    = "roles/bigquery.jobUser"
  member  = "serviceAccount:${google_service_account.dbt_service_acct.email}"
}

# Read every bronze table, never write
resource "google_bigquery_dataset_iam_member" "dbt_bronze_viewer" {
  for_each = google_bigquery_dataset.bronze

  dataset_id = each.value.dataset_id
  role       = "roles/bigquery.dataViewer"
  member     = "serviceAccount:${google_service_account.dbt_service_acct.email}"
}

# Bronze tables are external: the query's caller reads their Parquet files
resource "google_storage_bucket_iam_member" "dbt_raw_viewer" {
  bucket = google_storage_bucket.raw.name
  role   = "roles/storage.objectViewer"
  member = "serviceAccount:${google_service_account.dbt_service_acct.email}"
}

# Create and replace tables, views and functions (routines) in each silver domain
resource "google_bigquery_dataset_iam_member" "dbt_silver_domain_editor" {
  for_each = google_bigquery_dataset.silver_domain

  dataset_id = each.value.dataset_id
  role       = "roles/bigquery.dataEditor"
  member     = "serviceAccount:${google_service_account.dbt_service_acct.email}"
}

# Retired with the silver dataset
resource "google_bigquery_dataset_iam_member" "dbt_silver_editor" {
  dataset_id = google_bigquery_dataset.silver.dataset_id
  role       = "roles/bigquery.dataEditor"
  member     = "serviceAccount:${google_service_account.dbt_service_acct.email}"
}

# dbt runs by impersonation from the gcloud login; no key file
resource "google_service_account_iam_member" "dbt_impersonation" {
  service_account_id = google_service_account.dbt_service_acct.name
  role               = "roles/iam.serviceAccountTokenCreator"
  member             = "user:${var.project_email}"
}
