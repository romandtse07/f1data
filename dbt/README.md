# dbt

Silver models over the bronze datasets, built into the `silver` dataset (`infra/terraform/bigquery.tf`).

## Setup

dbt has its own venv, so its dependencies stay out of `.venv`. From the repo root:

```powershell
.venv\Scripts\python -m venv .venv-dbt
.venv-dbt\Scripts\python -m pip install "dbt-core>=1.11" "dbt-bigquery>=1.11"
```

dbt runs as its own service account, impersonated from the host's gcloud login
(`gcloud auth application-default login`); no key file. The account reads the bronze datasets
and the lake files under them, and writes only to silver (`infra/terraform/dbt-iam.tf`).
The profile (`profiles.yml`, here) reads:

- `GCP_PROJECT`: tofu output `project_id`
- `DBT_SERVICE_ACCOUNT`: tofu output `dbt_sa_email`
- optionally `DBT_DATASET` and `BQ_LOCATION` (tofu outputs `silver_dataset`, `bronze_location`); defaults in `profiles.yml`

Run from this folder:

```powershell
$env:GCP_PROJECT = tofu "-chdir=../infra/terraform" output "-var-file=prod.tfvars" "-raw" project_id
$env:DBT_SERVICE_ACCOUNT = tofu "-chdir=../infra/terraform" output "-var-file=prod.tfvars" "-raw" dbt_sa_email
..\.venv-dbt\Scripts\dbt parse
..\.venv-dbt\Scripts\dbt build "--select" "+segment_times" "--vars" "{session_keys: [9472]}"
```

## Python UDFs

`functions/<name>.py` is a copy of a module in `src/f1data` (dbt can't read the body from
elsewhere). Edit the module, then run `.venv\Scripts\python dbt\sync_udfs.py` from the repo
root; `tests/multiviewer/test_udfs.py` fails while a copy is out of date.

They take no connection (they reach nothing outside BigQuery, and `packages` come from PyPI),
so the dbt account's roles cover creating and calling them: dataEditor on silver, jobUser.
Options dbt doesn't pass itself (`container_cpu`, `max_batching_rows`, ...) go under the function's
`meta.python_options`, which `macros/python_udf_options.sql` adds to the CREATE.

- `crossing_times`: `f1data.multiviewer.track_position.udf_crossing_times`. One call per
  driver-session: its location and car_data as arrays, the meeting's centerline and segment
  boundaries; returns every pass of a boundary, timed three ways.

## Models

The UDF is slow per call, so its inputs and output are stored and only new or changed sessions
go through it. `--vars "{session_keys: ...}"` (a key or a list) restages and retimes exactly
those; data that grows within an already staged session needs that. `--full-refresh` redoes all.

- `track_samples` (incremental): per session and driver, location and car_data as ordered arrays.
  Staged once, again when the session's car_data lands later.
- `track_lines`: per meeting and centerline method, the centerline arrays, the segment boundaries
  and `line_hash` over both.
- `track_crossings_raw` (incremental): the UDF's output per session and driver, against the
  `centerline_method` var. A session is retimed when it's new, restaged, or its line changed;
  the rows themselves say what was timed. Each session is its own partition (range in the
  `session_key_partitions` var), replaced by `insert_overwrite` in one MERGE.
- `track_crossings`: every boundary pass per session, driver and lap. A lap runs from its own
  s = 0 pass (or its date_start) to the next lap's.
- `segment_times`: seconds through each corner and straight per lap, by each timing method.
