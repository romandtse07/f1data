# The VM that runs the Airflow stack unattended: the same containers as `astro dev start`,
# from a checkout of the repo that keeps itself up to date (airflow-vm/startup.sh).
# Stopped and started by hand (gcloud or the console); tofu ignores whether it's running.

variable "airflow_vm_repo_url" {
  type        = string
  description = "HTTPS clone URL of the f1data repo; the VM clones it on first boot"
}

variable "airflow_vm_branch" {
  type        = string
  description = "Branch the VM checks out and follows; main except while a branch brings the VM up"
  default     = "main"
}

variable "airflow_vm_machine_type" {
  type        = string
  description = "Machine type; Airflow 3's five containers want about 8 GB"
  default     = "e2-standard-2"
}

locals {
  airflow_vm_zone = "us-central1-c"
}

resource "google_compute_instance" "airflow" {
  name         = "airflow"
  machine_type = var.airflow_vm_machine_type
  zone         = local.airflow_vm_zone

  allow_stopping_for_update = true

  boot_disk {
    # Postgres (run history, Variables such as fia_refused_at) lives on this disk.
    auto_delete = false
    initialize_params {
      image = "debian-cloud/debian-12"
      size  = 50
      type  = "pd-balanced"
    }
  }

  network_interface {
    subnetwork = google_compute_subnetwork.airflow.id
    # An ephemeral public IP, for egress only: the network lets nothing in but IAP's SSH.
    # Released while the VM is stopped, so nothing is billed for it then.
    access_config {}
  }

  # The hooks find this account through the metadata server: no key, no impersonation.
  service_account {
    email  = google_service_account.airflow_service_acct.email
    scopes = ["cloud-platform"]
  }

  shielded_instance_config {
    enable_secure_boot = true
  }

  metadata = {
    enable-oslogin = "TRUE"
    # tofu reads files as checked out; a CRLF checkout on Windows would break bash.
    startup-script  = replace(file("${path.module}/airflow-vm/startup.sh"), "\r\n", "\n")
    f1data-repo-url = var.airflow_vm_repo_url
    f1data-branch   = var.airflow_vm_branch
    raw-bucket      = google_storage_bucket.raw.name
    gcp-project     = var.project_id
    bronze-location = local.bq_location
  }

  lifecycle {
    # Running or stopped is decided by hand; an apply never starts or stops it.
    ignore_changes = [desired_status]
  }
}

# Daily snapshots of the boot disk (the Airflow database with it), a week kept.
resource "google_compute_resource_policy" "airflow_disk_snapshots" {
  name   = "airflow-disk-daily"
  region = "us-central1"

  snapshot_schedule_policy {
    schedule {
      daily_schedule {
        days_in_cycle = 1
        start_time    = "08:00"
      }
    }
    retention_policy {
      max_retention_days    = 7
      on_source_disk_delete = "KEEP_AUTO_SNAPSHOTS"
    }
  }

  depends_on = [google_project_service.apis]
}

resource "google_compute_disk_resource_policy_attachment" "airflow_disk_snapshots" {
  name = google_compute_resource_policy.airflow_disk_snapshots.name
  disk = google_compute_instance.airflow.name
  zone = local.airflow_vm_zone
}
