-- stat_facts for driver_race_scenarios: what each outcome at next_race would add, each metric
-- kept only for the scenario crofty_metrics gives it. Nationality and constructor droughts for
-- the win scenario are counted as stat_facts counts them, over the races before next_race.
with nr as (
  select * from {{ ref('next_race') }}
),

sc as (
  select * from {{ ref('driver_race_scenarios') }}
),

history as (
  select dr.*
  from {{ ref('driver_race') }} as dr
  cross join nr
  where dr.race_seq < nr.race_seq
),

driver_facts as (
  {{ driver_fact_rows('sc', extra=['scenario', 'driver_id']) }}
),

winners as (
  select sc.*, nc.country as home_country
  from sc
  left join {{ ref('nationality_countries') }} as nc on nc.nationality = sc.driver_nationality
  where sc.scenario = 'win'
),

nat_hist as (
  select
    h.driver_nationality as nationality,
    count(distinct h.race_seq) as nat_races,
    max(if(h.is_win, h.race_seq, null)) as prev_win_race_seq,
    array_agg(if(h.is_win, h.driver_name, null) ignore nulls order by h.race_seq desc limit 1)[safe_offset(0)]
      as prev_winner,
    max(if(h.is_win and h.country = nc.country, h.race_seq, null)) as prev_home_win_race_seq,
    array_agg(
      if(h.is_win and h.country = nc.country, h.driver_name, null) ignore nulls order by h.race_seq desc limit 1
    )[safe_offset(0)] as prev_home_winner
  from history as h
  left join {{ ref('nationality_countries') }} as nc on nc.nationality = h.driver_nationality
  group by 1
),

-- Home races with a driver of the nationality since its last home win.
home_since as (
  select h.driver_nationality as nationality, count(distinct h.race_seq) as home_races
  from history as h
  join {{ ref('nationality_countries') }} as nc on nc.nationality = h.driver_nationality
  left join nat_hist as n on n.nationality = h.driver_nationality
  where h.country = nc.country and h.race_seq > coalesce(n.prev_home_win_race_seq, 0)
  group by 1
),

nat_facts as (
  select
    w.race_seq,
    w.scenario,
    w.driver_id,
    f.metric,
    '-' as scope,
    'nationality' as subject_type,
    w.driver_nationality as subject_id,
    w.driver_nationality as subject_name,
    w.driver_name,
    f.value,
    f.ref_race_seq,
    f.ref_driver
  from winners as w
  left join nat_hist as n on n.nationality = w.driver_nationality
  left join home_since as hs on hs.nationality = w.driver_nationality
  cross join unnest([
    struct(
      'nationality_win_drought' as metric,
      cast(if(n.prev_win_race_seq is null or w.race_seq - n.prev_win_race_seq > 1,
        coalesce(w.race_seq - n.prev_win_race_seq, coalesce(n.nat_races, 0) + 1), null) as float64) as value,
      n.prev_win_race_seq as ref_race_seq, n.prev_winner as ref_driver
    ),
    (
      'home_win',
      if(w.country = w.home_country and (n.prev_home_win_race_seq is null or coalesce(hs.home_races, 0) >= 1),
        coalesce(hs.home_races, 0) + 1, null),
      n.prev_home_win_race_seq, n.prev_home_winner
    )
  ]) as f
  where f.value is not null
),

con_race as (
  select
    re.constructor_id,
    ra.race_seq,
    logical_or(re.position_text = '1') as won,
    array_agg(if(re.position_text = '1', re.driver_name, null) ignore nulls limit 1)[safe_offset(0)] as winner,
    row_number() over (partition by re.constructor_id order by ra.race_seq) as con_race_number
  from {{ ref('stg_jolpica__results') }} as re
  join {{ ref('races') }} as ra using (season, round)
  cross join nr
  where re.position_text != 'W' and ra.race_seq < nr.race_seq
  group by 1, 2
),

con_hist as (
  select
    constructor_id,
    max(con_race_number) as con_races,
    array_agg(if(won, struct(race_seq, winner, con_race_number), null) ignore nulls order by race_seq desc limit 1)[
      safe_offset(0)
    ] as last_win
  from con_race
  group by 1
),

con_facts as (
  select
    w.race_seq,
    w.scenario,
    w.driver_id,
    'constructor_win_drought' as metric,
    '-' as scope,
    'constructor' as subject_type,
    w.constructor_id as subject_id,
    w.constructor_name as subject_name,
    w.driver_name,
    cast(coalesce(c.con_races, 0) + 1 - coalesce(c.last_win.con_race_number, 0) as float64) as value,
    c.last_win.race_seq as ref_race_seq,
    c.last_win.winner as ref_driver
  from winners as w
  left join con_hist as c on c.constructor_id = w.constructor_id
  where c.last_win is null or coalesce(c.con_races, 0) + 1 - c.last_win.con_race_number > 1
),

facts as (
  select race_seq, scenario, driver_id, metric, scope, subject_type, subject_id, subject_name, driver_name,
    value, ref_race_seq, ref_driver
  from driver_facts
  union all
  select * from nat_facts
  union all
  select * from con_facts
)

select
  format('if/%s/%s/%s/%s/%s/%s', f.scenario, f.driver_id, f.metric, f.scope, f.subject_type, f.subject_id) as fact_id,
  f.race_seq,
  nr.season,
  nr.round,
  f.metric,
  f.scope,
  f.subject_type,
  f.subject_id,
  f.subject_name,
  f.driver_name,
  f.value,
  f.ref_race_seq,
  f.ref_driver,
  f.driver_id,
  f.scenario
from facts as f
cross join nr
join {{ ref('crofty_metrics') }} as m on m.metric = f.metric and m.scenario = f.scenario
