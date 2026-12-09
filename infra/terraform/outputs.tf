output "raw_bucket" {
  description = "Raw lake bucket; Airflow uploads here"
  value       = google_storage_bucket.raw.name
}

output "airflow_sa_email" {
  description = "Service account Airflow impersonates"
  value       = google_service_account.airflow_service_acct.email
}

output "project_id" {
  value = var.project_id
}