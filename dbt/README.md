# dbt

Silver models over the bronze datasets, built into one dataset per subject area,
`silver_<domain>`: each model folder names its domain with `+schema` in `dbt_project.yml`, and
`macros/generate_schema_name.sql` routes it there. The datasets come from tofu (`silver_domains`
in `infra/terraform/bigquery.tf`): dbt can't create datasets, so a new domain is added there
first, then applied. A model folder without a domain fails to build.

## Setup

dbt has its own venv, so its dependencies stay out of `.venv`. From the repo root:

```powershell
.venv\Scripts\python -m venv .venv-dbt
.venv-dbt\Scripts\python -m pip install "dbt-core>=1.11" "dbt-bigquery>=1.11"
```

dbt runs as its own service account, impersonated from the host's gcloud login
(`gcloud auth application-default login`); no key file. The account reads the bronze datasets
and the lake files under them, and writes only to the silver datasets (`infra/terraform/dbt-iam.tf`).
The profile (`profiles.yml`, here) reads:

- `GCP_PROJECT`: tofu output `project_id`
- `DBT_SERVICE_ACCOUNT`: tofu output `dbt_sa_email`
- optionally `BQ_LOCATION` (tofu output `bronze_location`); default in `profiles.yml`

The dataset prefix, `silver`, is fixed in `profiles.yml`: the dbt account can write only to the
`silver_<domain>` datasets, so there's no scratch prefix to point it at.

Run from this folder:

```powershell
$env:GCP_PROJECT = tofu "-chdir=../infra/terraform" output "-var-file=prod.tfvars" "-raw" project_id
$env:DBT_SERVICE_ACCOUNT = tofu "-chdir=../infra/terraform" output "-var-file=prod.tfvars" "-raw" dbt_sa_email
..\.venv-dbt\Scripts\dbt parse
..\.venv-dbt\Scripts\dbt build "--select" "+segment_times"
```

## Models

The crossings themselves are computed in Airflow (the multiviewer_track_crossings DAG) into
`bronze_multiviewer.track_crossings`; the models here are SQL over it and rebuild whole.

- `track_crossings`: every boundary pass per session, driver and lap, for the
  `centerline_method` var. A lap runs from its own s = 0 pass (the one at its date_start, or
  where the lap before ended when OpenF1's date_start is off and that lap's own pass was at its
  date_start; failing both, its date_start) to
  the next lap's, and never past the car's next time round (a pass whose segment isn't past the
  one before, by the line or the pit lane). No car comes round quicker than `min_lap_us`: a drop
  of `jitter_segments` or fewer within it is a spin, a drop within it of the last wrap a
  re-crossing. An s = 0 pass belongs only to the lap it starts.
- `segment_times`: seconds through each corner and straight per lap, by each timing method:
  the next pass of the segment's end after its start, by time. A segment entered again within
  a lap keeps its last entry.

Race control (`silver_race_control`), from OpenF1's race control messages, read from their text:

- `steward_messages`: every message about an incident, a penalty or a lap's time, classified
  (`kind`, `incident_status`, `penalty_type`), with its reason, location and the cars it names.
- `penalties`: one row per penalty, with how it was served (`served_how`). A time penalty is
  served at the car's next stop if it makes one, else added to its race time. A stop is
  paired with a "PENALTY SERVED" message where there is one, else placed at the next stop
  (`served_inferred`).
- `race_control_codes` (a seed, `seeds/race_control/`): every code the models above emit, by
  field, with what it means. The tests check each coded column against it, so a new code goes
  there first.
- `affected_laps`: the laps a decision touched: a serving stop's in-lap and out-lap (slower for
  it), and laps whose time was deleted (still in the laps data, but not counted).

FIA documents (`silver_documents`), from `bronze_fia.document_index`: every season document in
the lake, classified from its title in Python (`f1data.fia.document_index`, the
`fia_document_index` DAG), not here.

- `fia_documents`: one row per document, with its category, kind and (for the stewards')
  offence, the cars named, and its OpenF1 meeting and session where it can be placed.
- `fia_document_cars`: one row per car a document names, with the driver OpenF1 has in it at
  that meeting; `is_addressed` marks the car a summons, infringement or decision is about.
- `fia_document_codes` (a seed, `seeds/documents/`): the codes in category, kind and offence.
  It repeats the vocabularies in `f1data.fia.document_index`, and a unit test keeps the two the same.

Race history (`silver_history`), from Jolpica (`bronze_jolpica`, back to 1950): "Crofty" lines,
the obscure "first since" stats a commentator reads out.

- `races`: every championship race run, numbered in order (`race_seq`); the Indianapolis 500
  left out.
- `driver_race`: one row per driver and race started, with running counts over the career:
  wins, podiums, streaks, the last win, wins at the circuit, age.
- `stat_facts`: every notable thing at every race, one row per metric and subject (a driver, a
  nationality or a constructor): won from P14, a fifth straight podium, a first Finnish win in
  80 races.
- `crofty_metrics` (a seed, `seeds/history/`): each metric's comparison, whether it's read
  against anyone's last time or the subject's own, and its sentence. A new metric is a row here
  and a branch in `stat_facts`.
- `crofty_lines`: every fact as a sentence, against the last time it happened, with
  `years_since`. `analyses/history/crofty_says.sql` picks one for a race, weighted by it.
- `nationality_countries` (a seed): a driver nationality and its country, for home wins; a
  test fails on a nationality it lacks.
