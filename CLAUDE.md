# f1data

An OpenF1 extract package (`src/f1data`), Astro Airflow DAGs (`airflow/`) and GCS infrastructure in OpenTofu (`infra/`). Developed on Windows.

## Where code goes
- `src/f1data`: everything about the API, schemas, the parquet format and the lake layout. It must not import Airflow.
- `airflow/dags`, `airflow/include`: orchestration only. That covers how much to pull per task, temp directories and uploading to GCS.

## Non-standard wiring
- **The DAGs import `f1data` from a mounted folder, not an installed package.** [airflow/docker-compose.override.yml](airflow/docker-compose.override.yml) mounts `../src` into the scheduler, dag-processor and triggerer, and adds it to `PYTHONPATH`. Changes to `src/` reach Airflow without rebuilding the image. A new dependency of `f1data` must also be added to `airflow/requirements.txt`.
- **GCP credentials come from the host's gcloud login.** The containers mount `%APPDATA%\gcloud` read-only. Run `gcloud auth application-default login` on the host. There is no key file.
- **`airflow/.env` is generated and gitignored.** [sync-airflow-env.ps1](sync-airflow-env.ps1) builds it from the tofu outputs, using `infra/terraform/prod.tfvars`, which is also gitignored. Run the script from the repo root after any infrastructure change.
- **When writing commands for the user, quote PowerShell args that start with a dash:** `"-var-file=prod.tfvars"`, `"-chdir=infra/terraform"`.

## Shared resources
- **OpenF1 rate limit.** One limit covers the user's IP. Don't run live API probes while an extract (Airflow or local) is running. Ask first.
- **GCS raw bucket.** There is a single prod bucket and no dev prefix yet. Only one Airflow stack should be writing to it at a time.

## Worktrees and parallel work
- **Location.** Worktrees go in `.claude/worktrees/<name>/` (gitignored). Branches are shared through the main `.git`. Remove a worktree with `git worktree remove`, not by deleting the folder.
- **What a new worktree doesn't have.** It starts from a commit, so uncommitted changes in the main checkout aren't there. It also lacks the gitignored files it may need:
  - `.venv`: point at the main one or build a new one
  - `airflow/.env`: copy it from the main checkout
  - `infra/terraform/prod.tfvars`: copy only if the worktree needs tofu
- **Running Airflow.** Run only one local Airflow stack at a time, from whichever checkout is being tested. The reasons:
  - Both stacks would use the same host ports (UI and Postgres).
  - Both would write to the same bucket.
  - Both would share the OpenF1 rate limit.
- **Parallel Airflow work.** Edit and unit-test in the worktree. Then do one of these:
  - Stop the main stack and run `astro dev start` from the worktree's `airflow/`.
  - Merge the branch and test in the main checkout.

  Each stack mounts its own checkout's `../src`, so the running stack always reflects the checkout it was started from.
- **Git.** Don't commit, push or merge unless asked. Branch off `main` before committing.

## Style
Python is indented 4 spaces (PEP 8). Terraform, YAML and the like are indented 2.
