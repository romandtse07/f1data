# The datasets the bronze and silver ones in bigquery.tf replace: one per source and one per
# domain. Kept only until the new tables are checked; then delete this file and apply.
locals {
  lake_sources   = toset(["openf1", "multiviewer", "jolpica", "fia"])
  silver_domains = toset(["staging", "track_position", "race_control", "documents", "history", "strategy"])
}

resource "google_bigquery_dataset" "bronze" {
  for_each = local.lake_sources

  dataset_id  = "bronze_${each.key}"
  description = "External tables over the raw ${each.key} Parquet lake, created by the Airflow f1_bigquery_external_tables DAG"
  location    = local.bq_location

  # Everything in it can be rebuilt: external tables, and tables DAGs or dbt make.
  delete_contents_on_destroy = true

  labels = {
    managed_by = "airflow"
    layer      = "bronze"
    source     = each.key
  }

  depends_on = [google_project_service.apis]
}

resource "google_bigquery_dataset_iam_member" "airflow_bronze_editor" {
  for_each = google_bigquery_dataset.bronze

  dataset_id = each.value.dataset_id
  role       = "roles/bigquery.dataEditor"
  member     = "serviceAccount:${google_service_account.airflow_service_acct.email}"
}

resource "google_bigquery_dataset_iam_member" "dbt_bronze_viewer" {
  for_each = google_bigquery_dataset.bronze

  dataset_id = each.value.dataset_id
  role       = "roles/bigquery.dataViewer"
  member     = "serviceAccount:${google_service_account.dbt_service_acct.email}"
}

resource "google_bigquery_dataset" "silver_domain" {
  for_each = local.silver_domains

  dataset_id  = "silver_${each.key}"
  description = "${each.key} models built by the dbt project in dbt/ from the bronze datasets"
  location    = local.bq_location # with bronze: a query can't span locations

  # Everything in it can be rebuilt: external tables, and tables DAGs or dbt make.
  delete_contents_on_destroy = true

  labels = {
    managed_by = "dbt"
    layer      = "silver"
    domain     = each.key
  }

  depends_on = [google_project_service.apis]
}

resource "google_bigquery_dataset_iam_member" "dbt_silver_domain_editor" {
  for_each = google_bigquery_dataset.silver_domain

  dataset_id = each.value.dataset_id
  role       = "roles/bigquery.dataEditor"
  member     = "serviceAccount:${google_service_account.dbt_service_acct.email}"
}
