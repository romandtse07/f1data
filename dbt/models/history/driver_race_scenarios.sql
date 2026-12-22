-- Each driver's driver_race row as it would be at next_race, per outcome (scenario): win (P1),
-- podium (P3), points (P10), dnf (retires), start (just starts: start milestones). Worked out
-- from the driver's last real row before that race. The drivers and grid come from the race's
-- own results when it's been run (a replay), else its qualifying (the qualifying order, not the
-- grid after penalties), else the last race run, with no grid.
with nr as (
  select * from {{ ref('next_race') }}
),

history as (
  select dr.*
  from {{ ref('driver_race') }} as dr
  cross join nr
  where dr.race_seq < nr.race_seq
),

entry_sources as (
  select
    1 as source, re.driver_id, re.driver_name, re.driver_nationality, re.date_of_birth,
    re.constructor_id, re.constructor_name, re.grid
  from {{ ref('stg_jolpica__results') }} as re
  join nr using (season, round)
  where re.position_text != 'W'
  union all
  select
    2, q.driver_id, q.driver_name, q.driver_nationality, q.date_of_birth,
    q.constructor_id, q.constructor_name, q.position
  from {{ ref('stg_jolpica__qualifying') }} as q
  join nr using (season, round)
  union all
  select
    3, h.driver_id, h.driver_name, h.driver_nationality, h.date_of_birth,
    h.constructor_id, h.constructor_name, null
  from history as h
  where h.race_seq = (select max(race_seq) from history)
),

best_source as (
  select min(source) as source from entry_sources
),

-- One row per driver (a shared drive lists a driver twice), from the best source there is.
entries as (
  select e.* except (source)
  from entry_sources as e
  join best_source using (source)
  qualify row_number() over (partition by e.driver_id order by if(e.grid > 0, e.grid, null) asc nulls last) = 1
),

last_row as (
  select *
  from history
  qualify row_number() over (partition by driver_id order by race_seq desc) = 1
),

circuit_wins as (
  select h.driver_id, countif(h.is_win) as wins
  from history as h
  cross join nr
  where h.circuit_id = nr.circuit_id
  group by 1
),

scenarios as (
  select *
  from unnest([
    struct('win' as scenario, true as is_win, true as is_podium, true as is_points, false as is_dnf),
    ('podium', false, true, true, false),
    ('points', false, false, true, false),
    ('dnf', false, false, false, true),
    ('start', false, false, false, false)
  ])
)

select
  nr.race_seq,
  nr.season,
  nr.round,
  nr.race_date,
  nr.circuit_id,
  nr.country,
  s.scenario,
  e.driver_id,
  e.driver_name,
  e.driver_nationality,
  e.date_of_birth,
  e.constructor_id,
  e.constructor_name,
  -- As in driver_race: a pit-lane start (grid 0) counts as starting last.
  if(e.grid > 0, e.grid, if(e.grid = 0, starters.n, null)) as grid_effective,
  cast(null as int64) as laps,
  s.is_win,
  s.is_podium,
  s.is_points,
  s.is_dnf,
  coalesce(l.start_number, 0) + 1 as start_number,
  date_diff(nr.race_date, e.date_of_birth, day) / 365.25 as age_years,
  coalesce(l.career_wins, 0) + if(s.is_win, 1, 0) as career_wins,
  coalesce(l.career_podiums, 0) + if(s.is_podium, 1, 0) as career_podiums,
  if(s.is_win, coalesce(l.win_streak, 0) + 1, 0) as win_streak,
  if(s.is_podium, coalesce(l.podium_streak, 0) + 1, 0) as podium_streak,
  if(s.is_points, coalesce(l.points_streak, 0) + 1, 0) as points_streak,
  if(l.is_win, l.start_number, l.prev_win_start) as prev_win_start,
  if(l.is_win, l.race_seq, l.prev_win_race_seq) as prev_win_race_seq,
  coalesce(cw.wins, 0) + if(s.is_win, 1, 0) as circuit_wins,
  coalesce(l.career_dnfs, 0) + if(s.is_dnf, 1, 0) as career_dnfs,
  if(s.is_dnf, coalesce(l.dnf_streak, 0) + 1, 0) as dnf_streak,
  if(l.season = nr.season, l.season_dnfs, 0) + if(s.is_dnf, 1, 0) as season_dnfs,
  coalesce(l.career_lap1_dnfs, 0) as career_lap1_dnfs
from entries as e
cross join nr
cross join scenarios as s
cross join (select count(*) as n from entries) as starters
left join last_row as l on l.driver_id = e.driver_id
left join circuit_wins as cw on cw.driver_id = e.driver_id
