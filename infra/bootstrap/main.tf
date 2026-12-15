terraform {
  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "6.8.0"
    }
  }
}

variable "project_id" {
  type        = string
  description = "Project id"
}

variable "project_email" {
  type        = string
  description = "Your gcloud user, granted use of the state encryption key"
}

provider "google" {
  project = var.project_id
  region  = "us-central1"
  zone    = "us-central1-c"
}

resource "google_storage_bucket" "tf_state" {
  name          = "${var.project_id}-tfstate" # bucket names are global across all of GCS
  location      = "us-central1"               # must be a free-tier region
  storage_class = "STANDARD"

  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"

  versioning {
    enabled = true
  }

  lifecycle {
    prevent_destroy = true # stops `tofu destroy` from deleting your state bucket
  }
}

resource "google_project_service" "cloudkms" {
  project            = var.project_id
  service            = "cloudkms.googleapis.com"
  disable_on_destroy = false
}

# Key that encrypts the main config's state (see the encryption block in
# ../terraform/versions.tf). It lives here because it must exist before that
# config can read its own state. Key rings can never be deleted in GCP.
resource "google_kms_key_ring" "tofu_state" {
  name     = "tofu-state"
  location = "us-central1"

  depends_on = [google_project_service.cloudkms]
}

resource "google_kms_crypto_key" "tofu_state" {
  name            = "state"
  key_ring        = google_kms_key_ring.tofu_state.id
  rotation_period = "7776000s" # 90 days; old versions stay enabled, so old state still decrypts

  lifecycle {
    prevent_destroy = true # destroying it makes the encrypted state unreadable
  }
}

resource "google_kms_crypto_key_iam_member" "tofu_state_user" {
  crypto_key_id = google_kms_crypto_key.tofu_state.id
  role          = "roles/cloudkms.cryptoKeyEncrypterDecrypter"
  member        = "user:${var.project_email}"
}

output "state_bucket" {
  value = google_storage_bucket.tf_state.name
}

output "state_kms_key" {
  value = google_kms_crypto_key.tofu_state.id
}