# f1data

An extract package (`src/f1data`) with one subpackage per source (`openf1`, `jolpica`, `multiviewer`, `fia`), Astro Airflow DAGs (`airflow/`, likewise one folder per source) and GCS infrastructure in OpenTofu (`infra/`). Developed on Windows.

## Where code goes
- `src/f1data`: everything about the API, schemas, the parquet format and the lake layout. It must not import Airflow. Source-specific code goes in `src/f1data/<source>/`; only what every source shares sits at the top (`web.py` for timeouts, rate limiting and retryable errors; `lake.py`; `external_tables.py`).
- `airflow/dags`, `airflow/include`: orchestration only. That covers how much to pull per task, temp directories and uploading to GCS.
- `dbt/`: models over the bronze datasets, built into `silver`. dbt has its own venv, `.venv-dbt` (setup in `dbt/README.md`). A Python UDF's body is a copy of a module in `src/f1data`, refreshed by `dbt/sync_udfs.py`; `tests/multiviewer/test_udfs.py` fails when the copy drifts.
- A new kind of document for an existing source reuses that source's HTTP helper (session, pacing, refusal handling) rather than opening its own.

## Non-standard wiring
- **The DAGs import `f1data` from a mounted folder, not an installed package.** [airflow/docker-compose.override.yml](airflow/docker-compose.override.yml) mounts `../src` into the scheduler, dag-processor and triggerer, and adds it to `PYTHONPATH`. Changes to `src/` reach Airflow without rebuilding the image. A new dependency of `f1data` must also be added to `airflow/requirements.txt`.
- **GCP credentials come from the host's gcloud login.** The containers mount `%APPDATA%\gcloud` read-only. Run `gcloud auth application-default login` on the host. There is no key file.
- **`airflow/.env` is generated and gitignored.** [sync-airflow-env.ps1](sync-airflow-env.ps1) builds it from the tofu outputs, using `infra/terraform/prod.tfvars`, which is also gitignored. Run the script from the repo root after any infrastructure change.
- **Tofu state is encrypted with a KMS key.** The encryption block in [infra/terraform/versions.tf](infra/terraform/versions.tf) uses a key created by [infra/bootstrap](infra/bootstrap/main.tf), whose own state is a local file in the main checkout. Every tofu command in `infra/terraform`, including `init` and the `tofu output` in `sync-airflow-env.ps1`, needs the host's gcloud login to have encrypt/decrypt on that key. Never destroy the key: the state can't be read without it.
- **When writing commands for the user, quote PowerShell args that start with a dash:** `"-var-file=prod.tfvars"`, `"-chdir=infra/terraform"`.

## Shared resources
- **OpenF1 rate limit.** One limit covers the user's IP. Don't run live API probes while an extract (Airflow or local) is running. Ask first.
- **GCS raw bucket.** There is a single prod bucket and no dev prefix yet. Only one Airflow stack should be writing to it at a time.
- **fia.com blocks the whole IP.** On 2026-12-14 a faster pace drew 429s within minutes, and the block outlasted the run and covered browsing too. Every fia.com request goes through `f1data/fia/client.py`, which paces requests and stops on the first 403/429; a new FIA document kind reuses it. A DAG that makes one request per task paces its tasks itself, since each task is a fresh process, and every fia.com task runs in the one-slot Airflow pool `fia`, so two DAGs never request at once. Every fia.com task runs inside `fia_requests()` (`airflow/include/fia_refusals.py`): a refusal sets the Variable `fia_refused_at`, and while it's set every FIA task stops before requesting. Only the user clears it, once the block has lifted. Pools are tracked in `airflow/pools.json`; import it into any stack that lacks one of them (see `airflow/README.md`). Never send a request to fia.com without asking, not even one listing page.

## Testing
- Unit tests are in `tests/<source>/` and run with `.venv\Scripts\python -m pytest` from the repo root (`pytest.ini` puts `src` on the path). They must not touch the network.
- A parser for a live site is built against a page saved once into `tests/<source>/fixtures/`, not against repeated live requests.

## Tracking features and shared resources
State lives outside the repo, in `~/.work/f1data/` (`%USERPROFILE%\.work\f1data\`), so every worktree and session sees one copy and no branch carries it. Plain Markdown, readable as an Obsidian vault. Format: `README.md` there.
- **Features.** One file per feature the user asks for: `features/<yyyy-mm-dd>-<slug>.md`, made when the request comes in, with the user's words, a "done when" list and a status (`requested`, `in-progress`, `needs-airflow`, `in-review`, `done`, `parked`). Whoever is working on it keeps the status, branch and a dated log line current. Only the user moves a feature to `done` or `parked`; a merged PR is not "done" until they say so.
- **Leases.** One file per shared resource in `leases/` (`airflow.md`, `fia.com.md`, `openf1.md`, `bigquery.md`, `tofu.md`): holder, branch, since, purpose. No file means free. Take it with a create that fails if the file exists (PowerShell `New-Item` without `-Force`, bash `set -o noclobber`), and delete it right after. Never take or clear a lease someone else holds, even one that looks stale; tell the user. The Airflow lease covers triggering any DAG and the main checkout's branch, since the stack follows it. A lease doesn't replace asking: fia.com and OpenF1 still need the user's go-ahead.
- **Infra applied from a branch.** There's no dev project, so a tofu change is tried by applying it from its branch before merging, with the user's go-ahead. Take `leases/tofu.md` first and write in it the branch and a rollback (what to drop, then `tofu apply` from `main`). While it's held, nobody applies from `main` or another branch, since that would undo the change. Release it once the branch is merged and `main` applied, or after the rollback.
- **Who does what.** Agents in worktrees edit, test offline and commit on their branch, and move their feature to `needs-airflow` or `in-review` with a note on what's left. They take no leases, send no live requests, don't switch the main checkout, push or open PRs. The coordinating session does those one at a time, with the user's go-ahead.

## Worktrees and parallel work
- **Location.** Worktrees go in `.claude/worktrees/<name>/` (gitignored). Branches are shared through the main `.git`. Remove a worktree with `git worktree remove`, not by deleting the folder.
- **What worktrees are for.** Editing, unit tests and commits only. A worktree starts from a commit, so uncommitted changes in the main checkout aren't there. It also lacks the gitignored files it may need:
  - `.venv`: point at the main one or build a new one
  - `infra/terraform/prod.tfvars`: copy only if the worktree needs tofu. A tofu change applied from a branch isn't in `main` until that branch merges, so an apply from `main` would undo it. Tell the user when that's the case.
- **Airflow runs only from the main checkout, never from a worktree.** There is one stack: `astro dev start` in the main checkout's `airflow/`. Astro names a stack after its folder, so starting one in a worktree creates a separate stack with an empty database and none of the run history. Never suggest it. One stack also means one branch under test at a time, which the shared bucket and rate limits need anyway.
- **Testing a branch in Airflow.** Commit the work in the worktree, then release the branch there (`git worktree remove`, or switch the worktree to another branch), since git won't check out one branch in two folders. Then `git switch <branch>` in the main checkout. The stack mounts `src/` and `airflow/dags/`, so it picks the branch up without a restart, unless `airflow/requirements.txt`, the Dockerfile or `docker-compose.override.yml` changed. Ask the user before switching the main checkout's branch, take the Airflow lease while it's switched, and switch it back to `main` and release the lease afterwards.
- **Git.** Don't commit, push or merge unless asked. Branch off `main` before committing.

## Style
Python is indented 4 spaces (PEP 8). Terraform, YAML and the like are indented 2.
Docs and comments don't quote values that can change (a parameter's current setting, a count or measurement from one query); name the constant or describe it. Dated findings are the exception.
Nothing in the repo (code, docs, comments, commit messages, fixtures) names the user's personal paths or username. Use repo-relative paths, env vars, or `~` / `%USERPROFILE%`.
