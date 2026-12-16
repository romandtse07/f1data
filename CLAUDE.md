# f1data

An extract package (`src/f1data`) with one subpackage per source (`openf1`, `jolpica`, `multiviewer`, `fia`), Astro Airflow DAGs (`airflow/`, likewise one folder per source) and GCS infrastructure in OpenTofu (`infra/`). Developed on Windows.

## Where code goes
- `src/f1data`: everything about the API, schemas, the parquet format and the lake layout. It must not import Airflow. Source-specific code goes in `src/f1data/<source>/`; only what every source shares sits at the top (`web.py` for timeouts, rate limiting and retryable errors; `lake.py`; `external_tables.py`).
- `airflow/dags`, `airflow/include`: orchestration only. That covers how much to pull per task, temp directories and uploading to GCS.
- `dbt/`: SQL models over the bronze datasets, built into `silver`; setup and how to run it in `dbt/README.md`.

## Non-standard wiring
- **The DAGs import `f1data` from a mounted folder, not an installed package.** [airflow/docker-compose.override.yml](airflow/docker-compose.override.yml) mounts `../src` into the scheduler, dag-processor and triggerer, and adds it to `PYTHONPATH`. Changes to `src/` reach Airflow without rebuilding the image. A new dependency of `f1data` must also be added to `airflow/requirements.txt`.
- **GCP credentials come from the host's gcloud login.** The containers mount `%APPDATA%\gcloud` read-only. Run `gcloud auth application-default login` on the host. There is no key file.
- **`airflow/.env` is generated and gitignored.** [sync-airflow-env.ps1](sync-airflow-env.ps1) builds it from the tofu outputs, using `infra/terraform/prod.tfvars`, which is also gitignored. Run the script from the repo root after any infrastructure change.
- **Tofu state is encrypted with a KMS key.** The encryption block in [infra/terraform/versions.tf](infra/terraform/versions.tf) uses a key created by [infra/bootstrap](infra/bootstrap/main.tf), whose own state is a local file in the main checkout. Every tofu command in `infra/terraform`, including `init` and the `tofu output` in `sync-airflow-env.ps1`, needs the host's gcloud login to have encrypt/decrypt on that key. Never destroy the key: the state can't be read without it.
- **When writing commands for the user, quote PowerShell args that start with a dash:** `"-var-file=prod.tfvars"`, `"-chdir=infra/terraform"`.

## Shared resources
- **OpenF1 rate limit.** One limit covers the user's IP. Don't run live API probes while an extract (Airflow or local) is running. Ask first.
- **GCS raw bucket.** There is a single prod bucket and no dev prefix yet. Only one Airflow stack should be writing to it at a time.

## Worktrees and parallel work
- **Location.** Worktrees go in `.claude/worktrees/<name>/` (gitignored). Branches are shared through the main `.git`. Remove a worktree with `git worktree remove`, not by deleting the folder.
- **What worktrees are for.** Editing, unit tests and commits only. A worktree starts from a commit, so uncommitted changes in the main checkout aren't there. It also lacks the gitignored files it may need:
  - `.venv`: point at the main one or build a new one
  - `infra/terraform/prod.tfvars`: copy only if the worktree needs tofu. A tofu change applied from a branch isn't in `main` until that branch merges, so an apply from `main` would undo it. Tell the user when that's the case.
- **Airflow runs only from the main checkout, never from a worktree.** There is one stack: `astro dev start` in the main checkout's `airflow/`. Astro names a stack after its folder, so starting one in a worktree creates a separate stack with an empty database and none of the run history. Never suggest it. One stack also means one branch under test at a time, which the shared bucket and rate limits need anyway.
- **Testing a branch in Airflow.** Commit the work in the worktree, then release the branch there (`git worktree remove`, or switch the worktree to another branch), since git won't check out one branch in two folders. Then `git switch <branch>` in the main checkout. The stack mounts `src/` and `airflow/dags/`, so it picks the branch up without a restart, unless `airflow/requirements.txt`, the Dockerfile or `docker-compose.override.yml` changed. Ask the user before switching the main checkout's branch, since another session may be testing there, and switch it back to `main` afterwards.
- **Git.** Don't commit, push or merge unless asked. Branch off `main` before committing.

## Style
Python is indented 4 spaces (PEP 8). Terraform, YAML and the like are indented 2.
