provider "google" {
  project = var.project_id
  region  = "us-central1"
  zone    = "us-central1-c"
}

# The Org Policy API refuses user credentials without a quota project (org-policy.tf only).
provider "google" {
  alias                 = "quota"
  project               = var.project_id
  user_project_override = true
  billing_project       = var.project_id
}