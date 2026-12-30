# OpenMetadata's ingestion identity: reads BigQuery metadata (bronze, silver, gold) and lists
# the lake bucket. No data reads in BigQuery (profiling is off), no writes anywhere.
resource "google_service_account" "openmetadata_service_acct" {
  account_id   = "openmetadata-reader"
  display_name = "OpenMetadata"
  depends_on   = [google_project_service.apis]
}

# The BigQuery connector reads schemas and DDL through INFORMATION_SCHEMA queries
resource "google_project_iam_member" "openmetadata_bq_job_user" {
  project = var.project_id
  role    = "roles/bigquery.jobUser"
  member  = "serviceAccount:${google_service_account.openmetadata_service_acct.email}"
}

# Table and view metadata, not rows. Project-wide: the connector queries the region-level
# INFORMATION_SCHEMA views (TABLES, TABLE_STORAGE), which a dataset-level grant doesn't cover.
resource "google_project_iam_member" "openmetadata_bq_metadata" {
  project = var.project_id
  role    = "roles/bigquery.metadataViewer"
  member  = "serviceAccount:${google_service_account.openmetadata_service_acct.email}"
}

# The GCS connector looks the bucket up by name (storage.buckets.get)...
resource "google_storage_bucket_iam_member" "openmetadata_raw_bucket_reader" {
  bucket = google_storage_bucket.raw.name
  role   = "roles/storage.legacyBucketReader"
  member = "serviceAccount:${google_service_account.openmetadata_service_acct.email}"
}

# ...then lists objects and reads a sample Parquet file per lake table for its columns
resource "google_storage_bucket_iam_member" "openmetadata_raw_viewer" {
  bucket = google_storage_bucket.raw.name
  role   = "roles/storage.objectViewer"
  member = "serviceAccount:${google_service_account.openmetadata_service_acct.email}"
}

# Ingestion runs by impersonation from the gcloud login; no key file
resource "google_service_account_iam_member" "openmetadata_impersonation" {
  service_account_id = google_service_account.openmetadata_service_acct.name
  role               = "roles/iam.serviceAccountTokenCreator"
  member             = "user:${var.project_email}"

  # Refused under the organisation's member restriction until org-policy.tf allows the login.
  depends_on = [google_org_policy_policy.legacy_member_domains]
}
