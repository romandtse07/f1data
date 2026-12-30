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

output "bronze_location" {
  description = "Location the BigQuery datasets and their jobs run in"
  value       = local.bq_location
}

output "dbt_sa_email" {
  description = "Service account dbt impersonates"
  value       = google_service_account.dbt_service_acct.email
}

output "airflow_vm" {
  description = "The Airflow VM, as gcloud compute instances start/stop take it"
  value       = { name = google_compute_instance.airflow.name, zone = google_compute_instance.airflow.zone }
}

output "openmetadata_sa_email" {
  description = "Service account OpenMetadata ingestion impersonates"
  value       = google_service_account.openmetadata_service_acct.email
}
