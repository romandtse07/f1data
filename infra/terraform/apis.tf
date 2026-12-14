resource "google_project_service" "apis" {
  for_each = toset([
    "storage.googleapis.com",
    "iam.googleapis.com",
    "iamcredentials.googleapis.com",
    "bigquery.googleapis.com",
  ])

  project            = var.project_id
  service            = each.key
  disable_on_destroy = false
}