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

output "bronze_dataset" {
  description = "BigQuery dataset holding the bronze external tables"
  value       = google_bigquery_dataset.bronze.dataset_id
}

output "bronze_location" {
  description = "Location the bronze dataset and its jobs run in"
  value       = google_bigquery_dataset.bronze.location
}