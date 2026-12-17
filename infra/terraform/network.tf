# Airflow's own network. Nothing from the internet gets in: VPC networks deny all ingress unless
# a rule allows it, and the only rule here is SSH from Google's IAP proxy (the fallback way in).
# Egress is open, so the VM can reach the sources it extracts from.
resource "google_compute_network" "airflow" {
  name                    = "airflow"
  auto_create_subnetworks = false
  depends_on              = [google_project_service.apis]
}

resource "google_compute_subnetwork" "airflow" {
  name                     = "airflow"
  network                  = google_compute_network.airflow.id
  region                   = "us-central1"
  ip_cidr_range            = "10.10.0.0/24"
  private_ip_google_access = true
}

# The range IAP's TCP forwarding connects from, as Google documents it.
resource "google_compute_firewall" "airflow_iap_ssh" {
  name          = "airflow-iap-ssh"
  network       = google_compute_network.airflow.id
  direction     = "INGRESS"
  source_ranges = ["35.235.240.0/20"]

  allow {
    protocol = "tcp"
    ports    = ["22"]
  }
}

# Enabling Compute creates a default VM service account with Editor on the whole project.
# Nothing here uses it; take the role away, and leave it away if this resource is ever destroyed.
resource "google_project_default_service_accounts" "deprivilege" {
  project        = var.project_id
  action         = "DEPRIVILEGE"
  restore_policy = "NONE"
  depends_on     = [google_project_service.apis]
}
