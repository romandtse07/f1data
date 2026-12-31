# f1data

An extract package (`src/f1data`, one subpackage per source: `openf1`, `jolpica`, `multiviewer`, `fia`, `formula1`, and `track` for what we compute about the track), Astro Airflow DAGs (`airflow/`, one folder per source), dbt models (`dbt/`) and GCS/BigQuery infrastructure in OpenTofu (`infra/`). Developed on Windows.

## Where code goes
- `src/f1data`: APIs, schemas, the parquet format and the lake layout. It must not import Airflow. Source-specific code goes in `src/f1data/<source>/`; only what every source shares sits at the top. A new kind of document for a source reuses that source's HTTP helper.
- `airflow/dags`, `airflow/include`: orchestration only (how much to pull per task, temp directories, uploads).
- `dbt/`: SQL models over `bronze` (`<source>__<endpoint>` tables), built into `silver` as `<domain>__<model>`, and the star schema reports import, `gold`; setup and how to run it in `dbt/README.md`.
- `src/f1data/strategy`: tyre and pit stop models over silver tables. Not a source: it writes nothing to the lake.
- `openmetadata/`: the self-hosted catalog and the scripts that fill it; what names things in it is `f1data.openmetadata`.
- `research/`: one folder per investigation, its scripts and dated findings, run by hand. Nothing imports it; code a DAG or model needs goes in `src/f1data`.
- A script lives with what it serves, not in the root.

## Data assets hold everything
Models are reusable: the person using one decides what to leave out, in their tool.
- Never drop seasons, sessions, laps or rows to keep a table small, simple or on topic: no start-year var, no session filter. Getting data we have must never take a code change. A model covers fewer sessions only where the thing doesn't exist in the others (no places won in practice), and its description says so.
- Never round or shorten a value to keep a table small: a report can round, but can't get the decimals back.
- Anything someone might filter on is a column (a flag, a type, the value behind a cut-off), not a `where`.
- How to prune goes in the docs (`dbt/BI.md` for Power BI).
- Before calling a model done, compare its rows per season and session type with its source, and explain every gap to the user.

## Wiring that bites
- `.venv` is uv's: change dependencies with `uv add` or in `pyproject.toml`, never with `pip install`, and commit `uv.lock`. Never install `f1data` itself into a venv: worktrees sharing it would import the main checkout's `src/`.
- The DAGs import `f1data` from `src/`, mounted into the containers by `airflow/docker-compose.override.yml`, so `src/` changes need no rebuild. A new `f1data` dependency that a DAG imports also goes in `airflow/requirements.txt`.
- GCP credentials are the host's gcloud login (`gcloud auth application-default login`); there are no key files. Code never names an identity: the local Airflow connection impersonates the Airflow service account, dbt's profile the dbt one.
- `airflow/.env` is generated from the tofu outputs by `airflow/sync-airflow-env.ps1`; rerun it after an infra change. Tofu needs the gitignored `infra/terraform/prod.tfvars` and access to the state's KMS key: see `infra/README.md`. Never destroy that key.
- In commands for the user, quote PowerShell args that start with a dash: `"-var-file=prod.tfvars"`.

## Shared resources: ask first
- **fia.com blocks the whole IP**, browsing included. Never send it a request without asking, not even one page. Every request goes through `f1data/fia/client.py`; the DAG-side guards (pool, refusal Variable) are in `airflow/README.md`.
- **OpenF1** has one rate limit per IP. No live probes while an extract is running.
- **Everything is prod**: one GCS bucket, one BigQuery project. There's no dev. Two Airflow stacks write to it: the local one (development, branch tests) and the cloud VM's (unattended runs, `main` only; see `airflow/README.md`). Never run the same DAG on both at once, and start or stop the VM only when the user asks. To check on the VM, follow "Checking on the VM" in `airflow/README.md`: read-only, no lease needed.

## Coordinating work
Tracking lives outside the repo in `~/.work/f1data/`; its `README.md` has the format and lease mechanics. When starting or resuming, read `features/`, `leases/` and `git worktree list` first.
- **Features.** One file per request the user makes, with a status and a dated log kept current. Only the user marks one `done` or `parked`.
- **Leases.** `airflow`, `fia.com`, `openf1`, `bigquery` and `tofu`: take one before using the resource and release it right after. Never take one someone else holds. A lease doesn't replace asking the user.
- **Who does what.** Agents in worktrees edit, test offline and commit on their branch. Only the coordinating session takes leases, switches the main checkout, sends live requests, pushes and merges, one thing at a time, with the user's go-ahead.
- **Git.** Don't commit, push or merge unless asked. Branch off `main`.

## Worktrees, Airflow and infra
- Worktrees go in `.claude/worktrees/<name>/`; remove them with `git worktree remove`. They lack gitignored files: run `uv sync` for a `.venv` of their own, and copy `prod.tfvars` only for tofu.
- Local Airflow runs only from the main checkout (`astro dev start` in `airflow/`); one started in a worktree is a separate, empty stack. The VM follows `main` by itself, so a merge is a deploy there; schedules gated by `F1DATA_UNATTENDED` run only on the VM. To test a branch: commit, free the branch from its worktree, take the `airflow` lease, `git switch` the main checkout to it, test, switch back to `main` and release. Changes to `airflow/requirements.txt`, the Dockerfile or the compose override need a restart.
- With no dev project, a tofu change is tried by applying it from its branch, with the user's go-ahead, under the `tofu` lease with a rollback written in it. Nobody applies from anywhere else until the branch is merged and `main` applied.

## Testing
- Unit tests go in `tests/<source>/` and run with `.venv\Scripts\python -m pytest` from the repo root. No network.
- A parser for a live site is built against a page saved once into `tests/<source>/fixtures/`.

## Style
- Python is indented 4 spaces (PEP 8); Terraform, YAML and the like 2.
- Docs and comments name a constant rather than quote a value that can change; dated findings are the exception.
- Nothing in the repo names the user's personal paths or username.
