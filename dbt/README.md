# dbt

Silver models over the bronze datasets, built into the `silver` dataset (`infra/terraform/bigquery.tf`).

## Setup

dbt has its own venv, so its dependencies stay out of `.venv`. From the repo root:

```powershell
.venv\Scripts\python -m venv .venv-dbt
.venv-dbt\Scripts\python -m pip install "dbt-core>=1.11" "dbt-bigquery>=1.11"
```

Credentials are the host's gcloud login (`gcloud auth application-default login`). The profile
(`profiles.yml`, here) reads `GCP_PROJECT`, and optionally `DBT_DATASET` (default `silver`) and
`BQ_LOCATION` (default `us-central1`). Run from this folder:

```powershell
$env:GCP_PROJECT = "<project id>"
..\.venv-dbt\Scripts\dbt parse
..\.venv-dbt\Scripts\dbt build --select +segment_times --vars "{session_keys: [9472]}"
```

## Python UDFs

`functions/<name>.py` is a copy of a module in `src/f1data` (dbt can't read the body from
elsewhere). Edit the module, then run `.venv\Scripts\python dbt\sync_udfs.py` from the repo
root; `tests/dbt` fails while a copy is out of date.

- `crossing_times`: `f1data.multiviewer.track_position.udf_crossing_times`. One call per
  driver-session: its location and car_data as arrays, the meeting's centerline and segment
  boundaries; returns every pass of a boundary, timed three ways.

## Models

- `track_crossings` (incremental): every boundary pass per session, driver and lap. A run adds
  sessions not in the table yet; `--full-refresh` redoes them all, after a change to the UDF.
- `segment_times`: seconds through each corner and straight per lap, by each timing method.
