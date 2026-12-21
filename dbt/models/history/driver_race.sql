-- One row per driver and race started (withdrawn entries left out), with running counts over
-- the driver's career, this race included. A driver in two cars in one race (shared drives,
-- 1950s) keeps the better result. Streaks run over the driver's own starts. A DNF is a
-- retirement (position_text R); a disqualification isn't one.
with entries as (
  select
    ra.race_seq,
    ra.season,
    ra.round,
    ra.race_date,
    ra.circuit_id,
    ra.country,
    re.* except (season, round),
    safe_cast(re.position_text as int64) is not null as classified
  from {{ ref('stg_jolpica__results') }} as re
  join {{ ref('races') }} as ra using (season, round)
  where re.position_text != 'W'
),

starts as (
  select *
  from entries
  qualify row_number() over (partition by race_seq, driver_id order by classified desc, position) = 1
),

flagged as (
  select
    *,
    count(*) over (partition by race_seq) as starters,
    position_text = '1' as is_win,
    classified and position <= 3 as is_podium,
    points > 0 as is_points,
    position_text = 'R' as is_dnf,
    row_number() over (partition by driver_id order by race_seq) as start_number
  from starts
),

running as (
  select
    *,
    countif(is_win) over career as career_wins,
    countif(is_podium) over career as career_podiums,
    start_number - coalesce(max(if(is_win, null, start_number)) over career, 0) as win_streak,
    start_number - coalesce(max(if(is_podium, null, start_number)) over career, 0) as podium_streak,
    start_number - coalesce(max(if(is_points, null, start_number)) over career, 0) as points_streak,
    max(if(is_win, start_number, null)) over before as prev_win_start,
    max(if(is_win, race_seq, null)) over before as prev_win_race_seq,
    countif(is_win) over (
      partition by driver_id, circuit_id order by race_seq rows between unbounded preceding and current row
    ) as circuit_wins,
    countif(is_dnf) over career as career_dnfs,
    start_number - coalesce(max(if(is_dnf, null, start_number)) over career, 0) as dnf_streak,
    countif(is_dnf) over (
      partition by driver_id, season order by start_number rows between unbounded preceding and current row
    ) as season_dnfs,
    countif(is_dnf and laps = 0) over career as career_lap1_dnfs
  from flagged
  window
    career as (partition by driver_id order by start_number rows between unbounded preceding and current row),
    before as (partition by driver_id order by start_number rows between unbounded preceding and 1 preceding)
)

select
  race_seq,
  season,
  round,
  race_date,
  circuit_id,
  country,
  driver_id,
  driver_name,
  driver_nationality,
  date_of_birth,
  constructor_id,
  constructor_name,
  constructor_nationality,
  grid,
  -- A pit-lane start (grid 0) counts as starting last.
  if(grid > 0, grid, starters) as grid_effective,
  position,
  position_text,
  classified,
  points,
  laps,
  status,
  starters,
  is_win,
  is_podium,
  is_points,
  is_dnf,
  start_number,
  date_diff(race_date, date_of_birth, day) / 365.25 as age_years,
  career_wins,
  career_podiums,
  win_streak,
  podium_streak,
  points_streak,
  prev_win_start,
  prev_win_race_seq,
  circuit_wins,
  career_dnfs,
  dnf_streak,
  season_dnfs,
  career_lap1_dnfs
from running
