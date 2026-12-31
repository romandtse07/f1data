#!/bin/bash
# Startup script of the Airflow VM (infra/terraform/airflow-vm.tf). GCE runs it as root on every
# boot; each step is skipped when already done, so a reboot only brings the stack back up.
# Its output is in the serial console and in `journalctl -u google-startup-scripts`.
set -uo pipefail

REPO_DIR=/opt/f1data
VM_DIR=/opt/f1data-vm
log() { echo "f1data-startup: $*"; }
md() {
  curl -fsS -H "Metadata-Flavor: Google" \
    "http://metadata.google.internal/computeMetadata/v1/instance/attributes/$1"
}

# --- Tools -----------------------------------------------------------------------------------
command -v git >/dev/null || { apt-get update -q && apt-get install -yq git; }
command -v docker >/dev/null || curl -fsSL https://get.docker.com | sh
command -v astro >/dev/null || curl -sSL https://install.astronomer.io | bash -s

# --- The checkout, on the branch the VM follows ---------------------------------------------
branch=$(md f1data-branch)
[ -d "$REPO_DIR/.git" ] || git clone -q "$(md f1data-repo-url)" "$REPO_DIR"
git -C "$REPO_DIR" fetch -q origin "$branch" && git -C "$REPO_DIR" checkout -q -B "$branch" FETCH_HEAD \
  || log "could not check out $branch; running what's there"

# --- Airflow's environment ---------------------------------------------------------------------
# What sync-airflow-env.ps1 writes locally, minus impersonation: here the hooks run as the VM's own
# service account. F1DATA_UNATTENDED turns on the schedules only this stack runs.
project=$(md gcp-project)
cat > "$REPO_DIR/airflow/.env" <<EOF
AIRFLOW_VAR_RAW_BUCKET=$(md raw-bucket)
AIRFLOW_VAR_GCP_PROJECT=$project
AIRFLOW_VAR_BRONZE_LOCATION=$(md bronze-location)
AIRFLOW_CONN_GOOGLE_CLOUD_DEFAULT={"conn_type":"google_cloud_platform","extra":{"project":"$project"}}
F1DATA_UNATTENDED=1
EOF

# astro dev with what docker-compose.override.yml expects here: no host gcloud folder (an empty
# one stands in for it) and no credentials file, so the hooks fall back to the metadata server.
mkdir -p "$VM_DIR/appdata/gcloud"
cat > /usr/local/bin/f1data-astro <<EOF
#!/bin/bash
export APPDATA=$VM_DIR/appdata F1DATA_ADC_FILE=
cd $REPO_DIR/airflow && exec astro dev "\$@"
EOF
chmod +x /usr/local/bin/f1data-astro

# --- Following the branch: fast-forward every few minutes; rebuild only when the image changes -----
cat > /usr/local/bin/f1data-pull <<'EOF'
#!/bin/bash
set -euo pipefail
cd /opt/f1data
branch=$(curl -fsS -H "Metadata-Flavor: Google" \
  http://metadata.google.internal/computeMetadata/v1/instance/attributes/f1data-branch)
old=$(git rev-parse HEAD)
git fetch -q origin "$branch"
git merge -q --ff-only FETCH_HEAD
# DAGs and src/ are mounted, so a pull is live at once; these need the stack rebuilt.
if ! git diff --quiet "$old" HEAD -- airflow/Dockerfile airflow/requirements.txt airflow/packages.txt \
    airflow/docker-compose.override.yml airflow/pools.json; then
  echo "f1data-pull: image or stack files changed in $old..HEAD; restarting"
  f1data-astro restart
  f1data-astro run pools import /usr/local/airflow/pools.json
fi
EOF
chmod +x /usr/local/bin/f1data-pull

cat > /etc/systemd/system/f1data-pull.service <<'EOF'
[Unit]
Description=Fast-forward the f1data checkout the Airflow stack runs from
After=network-online.target docker.service

[Service]
Type=oneshot
ExecStart=/usr/local/bin/f1data-pull
EOF
cat > /etc/systemd/system/f1data-pull.timer <<'EOF'
[Unit]
Description=Pull f1data every few minutes

[Timer]
OnBootSec=10min
OnUnitActiveSec=5min

[Install]
WantedBy=timers.target
EOF
systemctl daemon-reload
systemctl enable -q --now f1data-pull.timer

# --- The stack -----------------------------------------------------------------------------------
# At a reboot Docker has already brought the old containers back. They're stopped first (the database is
# kept): astro would find port 8080 taken by them and move the UI to a random one, and an image change
# merged while the VM was off must not leave the old image running.
f1data-astro stop || log "nothing to stop (first boot?)"
f1data-astro start --no-browser || log "astro dev start failed"
f1data-astro run pools import /usr/local/airflow/pools.json || log "pools import failed"
log "done"
