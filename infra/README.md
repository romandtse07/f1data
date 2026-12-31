# Infrastructure

OpenTofu for the GCS lake, the BigQuery datasets and the service accounts. `infra/terraform` is the project; `infra/bootstrap` creates what its state needs.

## State and its key
- The state is in a GCS bucket and encrypted with a Cloud KMS key, configured in the encryption block of `terraform/versions.tf`.
- `bootstrap/` creates that key. Its own state is a local file in the main checkout, so bootstrap is only ever run from there.
- Every tofu command in `terraform/`, `init` and `output` included, needs the host's gcloud login to have encrypt/decrypt on the key. Never destroy the key: without it the state can't be read.

## Running it
From `infra/terraform`, with the gitignored `prod.tfvars` (copy `prod.tfvars.example`):

```powershell
tofu init "-var-file=prod.tfvars"
tofu plan "-var-file=prod.tfvars"
tofu apply "-var-file=prod.tfvars"
```

The encryption block reads variables, so `apply` of a saved plan still needs `"-var-file=prod.tfvars"`. After an apply, run `airflow/sync-airflow-env.ps1` (from any folder) to regenerate `airflow/.env`.

## The Airflow VM and its network
`network.tf` and `airflow-vm.tf` run the second Airflow stack (how it's used: `airflow/README.md`, "The cloud VM").
- `prod.tfvars` also sets `airflow_vm_repo_url`, the repo the VM clones (see `prod.tfvars.example`).
- The VM's network lets nothing in but SSH from IAP's range; it reaches the internet through an ephemeral public IP.
- Tofu ignores whether the VM is running (`desired_status`): it's started and stopped by hand. Its boot disk outlives the VM and is snapshotted daily.
- `airflow_vm_branch` is the branch the VM follows: `main`, except while a branch that changes the VM is applied from that branch (`"-var=airflow_vm_branch=<branch>"`); applying `main` after the merge puts it back.
- The startup script (`airflow-vm/startup.sh`) runs at every boot; a change to it reaches the VM at its next boot, not at the apply.
- Enabling the Compute API (2026-12-17) made two things tofu doesn't manage: a `default` network with firewall rules open to 0.0.0.0/0, deleted by hand the same day, and a default VM service account, whose Editor role `network.tf` takes away. In a fresh project, delete the `default` network again after the first apply.

## Applying from a branch
There's no dev project, so a change is tried by applying it from its branch before merging. A worktree needs its own copy of `prod.tfvars` and a `tofu init`. Until the branch merges and `main` is applied, an apply from `main` would undo the change; the `tofu` lease in the work tracker says who holds that and how to roll back.
