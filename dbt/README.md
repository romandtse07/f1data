# dbt

Silver models over the bronze tables, built into the `silver` dataset. A model's folder is its
domain and prefixes its table: `models/strategy/stint_laps.sql` is `silver.strategy__stint_laps`
(`macros/generate_alias_name.sql`), while `ref()` takes the plain name. Staging models keep
their own names (`silver.stg_openf1__laps`). A new domain is a new folder, nothing else; a
model outside one fails to build.

## Setup

dbt has its own venv, so its dependencies stay out of `.venv`. From the repo root:

```powershell
.venv\Scripts\python -m venv .venv-dbt
.venv-dbt\Scripts\python -m pip install "dbt-core>=1.12" "dbt-bigquery>=1.12" dbt-metricflow
```

dbt runs as its own service account, impersonated from the host's gcloud login
(`gcloud auth application-default login`); no key file. The account reads bronze
and the lake files under them, and writes only to silver and gold (`infra/terraform/dbt-iam.tf`).
The profile (`profiles.yml`, here) reads:

- `GCP_PROJECT`: tofu output `project_id`
- `DBT_SERVICE_ACCOUNT`: tofu output `dbt_sa_email`
- optionally `BQ_LOCATION` (tofu output `bronze_location`); default in `profiles.yml`

The dataset, `silver`, is fixed in `profiles.yml`, and `gold` in `dbt_project.yml` for `models/gold`. They
are the only ones the dbt account can write to, so there's no scratch dataset to point it at.

Run from this folder:

```powershell
$env:GCP_PROJECT = tofu "-chdir=../infra/terraform" output "-var-file=prod.tfvars" "-raw" project_id
$env:DBT_SERVICE_ACCOUNT = tofu "-chdir=../infra/terraform" output "-var-file=prod.tfvars" "-raw" dbt_sa_email
..\.venv-dbt\Scripts\dbt parse
..\.venv-dbt\Scripts\dbt build "--select" "+segment_times"
```

## Tests

Every test has a data quality dimension: accuracy (against another source or feed), completeness,
consistency (our data agrees with itself), integrity, uniqueness or validity. A type's default is in the
`test_dimensions` var, so a new column's `not_null` needs nothing. A new type goes there; a test in
`tests/*.sql` sets its own, `config(meta={'dimension': 'accuracy'})`, as can any test that differs from its
type. `tests/test_dbt_test_dimensions.py` fails on one without.

## Metrics

The measures reports use are dbt metrics, under `metrics` on the fact they are computed from
(`models/gold/_gold.yml`), described there like the columns. `dbt parse` fails on a broken one, and
OpenMetadata gets them with the rest of dbt. dbt can also run them, writing the joins itself:

```powershell
$env:PYTHONUTF8 = 1
..\.venv-dbt\Scripts\mf query --metrics pct_vs_field --group-by entry__team --where "{{ Dimension('session__season') }} = 2026 and {{ Dimension('session__session_name') }} = 'Race' and {{ Dimension('lap__is_representative') }}"
```

`mf list dimensions --metrics pct_vs_field` lists what one can be grouped and filtered by. It reads the
last `dbt parse`.

## Models

The crossings themselves are computed in Airflow (the track_crossings DAG) into
`bronze.track__crossings`, from every car's place round the lap (`bronze.track__placements`); the models here are SQL over it and rebuild whole.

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
- `sector_lines`: where each meeting's sector lines are, from official sector times and the cars' places round the lap.
- `corner_classes`: each corner of a meeting slow, medium or fast by the field's median
  minimum speed over clean push laps (`push_lap_ratio`, `corner_slow_below_kmh`,
  `corner_fast_above_kmh`). Numbered corners taken flat count as fast; kinks (bends with no number) aren't classed.
  `analyses/track_position/team_vs_field.sql` puts the two together: each team's time per
  corner class and top speed against the field, per season.
- `corner_names` (a seed, `seeds/track_position/`): corner names by MultiViewer corner number,
  kept by hand, which `segment_times` adds as `corner_name`. Each row's `basis` says how sure
  it is. When MultiViewer renumbers a circuit, close the old rows with `last_layout_year` and
  add new ones; the `corner_names_layout_changed` test warns (without failing the build) when a
  newer layout year's corners differ from the one the rows were checked against.

- Strategy (`silver.strategy__*`): `stint_laps` is every lap, of any session, in a known
  tyre stint, with tyre age, the gap to the car ahead, weather, `lap_telemetry` (how much of the
  lap was flat out or lift-and-coast, from car_data) and `is_green` for laps a degradation fit
  can use; `neutralised_laps` finds SC, VSC and red-flag laps by the field's pace; `pit_stops`
  is every pit lane visit, with OpenF1's missing ones estimated from the out-laps; `pit_visits` is
  each race pit lane visit by time, and from when to when a place lost is down to it; `pit_loss`
  is each stop's cost against the field on the same laps. The fit and the pit-strategy simulator
  over them are Python, in `f1data.strategy`.

### How far to trust segment_times

`analyses/track_position/` measures it: `dbt compile "--select" "path:analyses"`, then run the
SQL in `target/compiled/f1data/analyses/` (read-only). The only official time to check against
is OpenF1's `lap_duration`, so everything is checked on whole laps (segments summed). Each
crossing is timed on its own, so error doesn't build up over a lap: a lap's error is two
crossings', like one segment's. Findings (2026-12-21, speed_fit, ~178k laps):

- **Use speed_fit, or position_fit; not linear.** Single lap median error 15 ms, p95 110 ms
  (`lap_error`). The accuracy notes in `research/track_position/position.md` find about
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
  (worse, per `position.md`).

Race control (`silver.race_control__*`), from OpenF1's race control messages, read from their text:

- `steward_messages`: every message about an incident, a penalty or a lap's time, classified
  (`kind`, `incident_status`, `penalty_type`), with its reason, location and the cars it names.
- `penalties`: one row per penalty, with how it was served (`served_how`). A time penalty is
  served at the car's next stop if it makes one, else added to its race time. A stop is
  paired with a "PENALTY SERVED" message where there is one, else placed at the next stop
  (`served_inferred`). The stewards' documents add the ones never announced, grid places, fines and
  reprimands included, and the official race time tells which were really added to it.
- `neutralisations`: safety cars, VSCs and red flags of every session by race control's messages, start
  to end.
- `incident_fault`: who the stewards held at fault in incidents between cars, from
  `bronze.fia__decisions`.
- `race_control_codes` (a seed, `seeds/race_control/`): every code the models above emit, by
  field, with what it means. The tests check each coded column against it, so a new code goes
  there first.
- `affected_laps`: the laps a decision touched: a serving stop's in-lap and out-lap (slower for
  it), and laps whose time was deleted (still in the laps data, but not counted).

Racecraft (`silver.racecraft__*`): where places were won and lost.

- `race_ledger`: every place each car won or lost, a row each, with the time, lap, segment, reason and
  sub-reason. For where a team gains and loses, filter on `team_name` and sum `places`.
- `position_changes`: what it is made of, one row per change of place. Facts only: a car passed while
  it pits, or passing from the pit lane, is a `pit_stop`, whatever the strategy. Lap 1 is `on_track`,
  with its own sub-reason. `source` says how a change is known: OpenF1's
  overtakes (`feed`) or `inferred_changes`. `pass_segment` is where a pass began, and
  `pass_located_by` how far to trust it.
- `position_change_context`: what a change meant, by our own definitions: undercut, overcut, pit cycle
  or another strategy, what each car's stop was made under and how far apart they were, a slow car, an
  incident and whose fault. Join on `change_id`.
- `inferred_changes`: the ones the feed misses, from the order at the line, laps completed, penalties
  added to finish times, and disqualifications. Never from finishing places, so the classification
  can check it: the test `race_ledger_adds_up` warns about any car that doesn't get there, and
  `position_changes_replay` about any race whose changes don't give the order at the line lap by lap
  (`replay_max_wrong_share`). `place_order_quality` has each race's figures. `places_won_at_once` warns about one car passing many in an instant.
- What they are built from: `race_ends` (grid and finish time), `crossing_swaps` (order by the
  crossings: good for where a pass was, too noisy to count by), `strategy`'s `pit_visits` and
  `race_control`'s `incident_fault` and `neutralisations`.
- `gaps_ahead`: the car ahead on the road at every segment boundary; `traffic` (time spent behind
  others per lap, and what it cost) and `battles` (who chased whom, for how long, how it ended, and
  whether alone or in a train) are
  built on it.
- `racecraft_codes` (a seed, `seeds/racecraft/`): every code the models above emit.

Pace (`silver.pace__*`) and season (`silver.season__*`): a star schema for a BI tool, at the finest
detail there is, with every qualifier as a column to filter on.

- `lap_segments` (fact): a car through a corner or straight on a lap, with its times and speeds.
- `sector_segments`: which corners and straights are in each sector, and how much of each.
  `sum(vs_field_s) / sum(field_time_s)` is how much slower than the field, however it is grouped;
  the gap between two teams is the difference of theirs.
- `laps`: tyre, weather, traffic, speed trap. Filter on `is_representative` (`is_pace_lap` for lap times), or on what it's made of.
- `segments`: the corners and straights, with the speeds and limits each corner was classed by.
- `sessions` and `entries` (driver, team, standings) also join to `race_ledger`.

Gold (`gold.dim_*`, `gold.fact_*`, in `models/gold`): the same as a smaller star for Power BI to import:
number keys, with every session, lap and decimal still there.
Building a report: read [BI.md](BI.md).

FIA documents (`silver.documents__*`), from `bronze.fia__document_index`: every season document in
the lake, classified from its title in Python (`f1data.fia.document_index`, the
`fia_document_index` DAG), not here.

- `fia_documents`: one row per document, with its category, kind and (for the stewards')
  offence, the cars named, and its OpenF1 meeting and session where it can be placed.
- `fia_document_cars`: one row per car a document names, with the driver OpenF1 has in it at
  that meeting; `is_addressed` marks the car a summons, infringement or decision is about.
- `fia_document_codes` (a seed, `seeds/documents/`): the codes in category, kind and offence.
  It repeats the vocabularies in `f1data.fia.document_index`, and a unit test keeps the two the same.

Race history (`silver.history__*`), from Jolpica (`bronze.jolpica__*`, back to 1950): "Crofty" lines,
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
  qualifying once it's in `bronze.jolpica__qualifying`; the history DAG has no schedule, so trigger it after
  qualifying. `analyses/history/crofty_ifs.sql` lists them.
- `nationality_countries` (a seed): a driver nationality and its country, for home wins; a
  test fails on a nationality it lacks.
