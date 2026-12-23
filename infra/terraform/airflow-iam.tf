resource "google_service_account" "airflow_service_acct" {
  account_id   = "airflow"
  display_name = "Airflow"
  depends_on   = [google_project_service.apis]
}

resource "google_storage_bucket_iam_member" "airflow_storage_membership" {
  bucket = google_storage_bucket.raw.name
  role   = "roles/storage.objectAdmin"
  member = "serviceAccount:${google_service_account.airflow_service_acct.email}"
}

# for impersonating the service member
resource "google_service_account_iam_member" "airflow_impersonation" {
  service_account_id = google_service_account.airflow_service_acct.name
  role               = "roles/iam.serviceAccountTokenCreator"
  member             = "user:${var.project_email}"
}

# Gemini on Vertex AI, for reading the FIA stewards' decisions (fia_decisions).
resource "google_project_iam_member" "airflow_vertex_user" {
  project = var.project_id
  role    = "roles/aiplatform.user"
  member  = "serviceAccount:${google_service_account.airflow_service_acct.email}"
}
