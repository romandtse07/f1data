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
  a lap keeps its last entry. Also the car's minimum and maximum speed through it (OpenF1
  `car_data`, wheel speed sampled a few times a second), its mean speed from `speed_fit_s`,
  and `is_clean_lap` (the lap's segments sum to within `clean_lap_max_err_s` of
  `lap_duration`). To aggregate: filter `is_clean_lap`, join drivers for the team.
  On a straight, `max_kmh` is its top speed; `stg_openf1__laps.st_speed` is the speed trap.
- `corner_classes`: each corner of a meeting slow, medium or fast by the field's median
  minimum speed over clean push laps (`push_lap_ratio`, `corner_slow_below_kmh`,
  `corner_fast_above_kmh`). Flat-out kinks count as fast corners.
  `analyses/track_position/team_vs_field.sql` puts the two together: each team's time per
  corner class and top speed against the field, per season.
- `corner_names` (a seed, `seeds/track_position/`): corner names by MultiViewer corner number,
  kept by hand, which `segment_times` adds as `corner_name`. Each row's `basis` says how sure
  it is. When MultiViewer renumbers a circuit, close the old rows with `last_layout_year` and
  add new ones; the `corner_names_layout_changed` test warns (without failing the build) when a
  newer layout year's corners differ from the one the rows were checked against.

- Strategy (`silver_strategy`): `stint_laps` is every race, sprint and practice lap in a known
  tyre stint, with tyre age, the gap to the car ahead, weather, `lap_telemetry` (how much of the
  lap was flat out or lift-and-coast, from car_data) and `is_green` for laps a degradation fit
  can use; `neutralised_laps` finds SC, VSC and red-flag laps by the field's pace; `pit_loss` is
  each stop's cost against the field on the same laps. The fit and the pit-strategy simulator
  over them are Python, in `f1data.strategy`.

### How far to trust segment_times

`analyses/track_position/` measures it: `dbt compile "--select" "path:analyses"`, then run the
SQL in `target/compiled/f1data/analyses/` (read-only). The only official time to check against
is OpenF1's `lap_duration`, so everything is checked on whole laps (segments summed). Each
crossing is timed on its own, so error doesn't build up over a lap: a lap's error is two
crossings', like one segment's. Findings (2026-12-21, speed_fit, ~178k laps):

- **Use speed_fit, or position_fit; not linear.** Single lap median error 15 ms, p95 110 ms
  (`lap_error`). The accuracy notes in `src/f1data/multiviewer/track_position.md` find about
  the same per crossing through corners as at the line.
- **Drop laps off by more than 0.1 s** (summed segments vs `lap_duration`, about 1 lap in 20)
  before averaging. Their error is partly shared with nearby cars (`nearby_cars`) but not
  enough to cancel in a delta, and it is what biases whole-session means (`averaging`).
- **Averages are fine.** Mean of 10 clean laps: p95 12 ms. Session mean of a driver with no
  lap off: p95 4 ms. Per team and season, clean laps against the session's mean are within
  1 ms of zero for every team (`team_bias`): crossings favour no team.
- **Single laps and single corners decide only gaps of about a tenth.** Two-driver segment
  deltas carry ~20-55 ms of noise; adjacent qualifiers' best laps differ by a median ~30 ms
  per segment (`corner_deltas`). Ranked by crossings, qualifying pairs under 0.05 s apart
  swap a quarter of the time, 0.05-0.1 s about 2%, beyond that under 1% (`qualifying_order`).
- Not checked here: segment-level bias (no official time per corner) and wet sessions
  (worse, per `track_position.md`).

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
  80 races, a 15th retirement of the season. Driver facts come from the `driver_fact_rows`
  macro, shared with `scenario_facts`.
- `crofty_metrics` (a seed, `seeds/history/`): each metric's comparison, whether it's read
  against anyone's last time or the subject's own, and its sentence. A new metric is a row here
  and a branch in `stat_facts`.
- `crofty_lines`: every fact as a sentence, against the last time it happened, with
  `years_since`, and `weight` for a random pick (capped by the `crofty_weight_cap_years` var, so
  first-evers don't swamp it). `analyses/history/crofty_says.sql` is an example pick.
- "If" lines before a race: `next_race` (the next calendar round, or a past one named by the
  `crofty_if_race` var to replay it), `driver_race_scenarios` (each driver's next row if they
  win, make the podium, score, retire or just start) and `scenario_facts`, read out in
  `crofty_lines` with a `scenario` against real history only. The drivers and grid come from
  qualifying once it's in `bronze_jolpica`; the history DAG has no schedule, so trigger it after
  qualifying. `analyses/history/crofty_ifs.sql` lists them.
- `nationality_countries` (a seed): a driver nationality and its country, for home wins; a
  test fails on a nationality it lacks.
