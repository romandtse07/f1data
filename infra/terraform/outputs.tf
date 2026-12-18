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

output "bronze_datasets" {
  description = "BigQuery datasets holding the bronze external tables, by lake source"
  value       = { for source, ds in google_bigquery_dataset.bronze : source => ds.dataset_id }
}

output "bronze_location" {
  description = "Location the bronze datasets and their jobs run in"
  value       = local.bq_location
}

output "silver_dataset" {
  description = "BigQuery dataset the dbt project builds into"
  value       = google_bigquery_dataset.silver.dataset_id
}

output "silver_datasets" {
  description = "BigQuery datasets the dbt project builds into, by domain"
  value       = { for domain, ds in google_bigquery_dataset.silver_domain : domain => ds.dataset_id }
}

output "dbt_sa_email" {
  description = "Service account dbt impersonates"
  value       = google_service_account.dbt_service_acct.email
}

output "airflow_vm" {
  description = "The Airflow VM, as gcloud compute instances start/stop take it"
  value       = { name = google_compute_instance.airflow.name, zone = google_compute_instance.airflow.zone }
}
