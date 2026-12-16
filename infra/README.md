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

The encryption block reads variables, so `apply` of a saved plan still needs `"-var-file=prod.tfvars"`. After an apply, run `sync-airflow-env.ps1` from the repo root to regenerate `airflow/.env`.

## Applying from a branch
There's no dev project, so a change is tried by applying it from its branch before merging. A worktree needs its own copy of `prod.tfvars` and a `tofu init`. Until the branch merges and `main` is applied, an apply from `main` would undo the change; the `tofu` lease in the work tracker says who holds that and how to roll back.
