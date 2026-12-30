resource "google_project_service" "apis" {
  for_each = toset([
    "storage.googleapis.com",
    "iam.googleapis.com",
    "iamcredentials.googleapis.com",
    "bigquery.googleapis.com",
    "compute.googleapis.com",
    "iap.googleapis.com",
    "secretmanager.googleapis.com",
    # Gemini, for reading the FIA documents.
    "aiplatform.googleapis.com",
    # Reading the org policies that restrict IAM members (the quickstart's defaults).
    "orgpolicy.googleapis.com",
  ])

  project            = var.project_id
  service            = each.key
  disable_on_destroy = false
}