terraform {
  required_providers {
    google = {
      source = "hashicorp/google"
      version = "6.8.0"
    }
  }
}

variable "project_id" {
  type        = string
  description = "Project id"
}

provider "google" {
  project = var.project_id
  region  = "us-central1"
  zone    = "us-central1-c"
}

resource "google_storage_bucket" "tf_state" {
  name          = "${var.project_id}-tfstate"  # bucket names are global across all of GCS
  location      = "us-central1"                        # must be a free-tier region
  storage_class = "STANDARD"

  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"

  versioning {
    enabled = true
  }

  lifecycle {
    prevent_destroy = true   # stops `tofu destroy` from deleting your state bucket
  }
}

output "state_bucket" {
  value = google_storage_bucket.tf_state.name
}