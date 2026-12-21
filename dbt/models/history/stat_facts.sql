-- Every notable thing at every race, one row per metric and subject: the list crofty_lines
-- searches. crofty_metrics (a seed) says how each metric is compared and read out.
-- scope narrows a metric's matches (circuit_wins: the same circuit); '-' when it doesn't.
-- driver_name is who did it; ref_race_seq and ref_driver, for metrics read against the
-- subject's own last time (crofty_metrics.since = own), when and who that was.
with dr as (
  select * from {{ ref('driver_race') }}
),

driver_facts as (
  select
    dr.race_seq,
    f.metric,
    f.scope,
    'driver' as subject_type,
    dr.driver_id as subject_id,
    dr.driver_name as subject_name,
    dr.driver_name,
    f.value,
    f.ref_race_seq,
    if(f.ref_race_seq is null, null, dr.driver_name) as ref_driver
  from dr
  cross join unnest([
    struct(
      'win_from_grid' as metric, '-' as scope, if(is_win, grid_effective, null) as value,
      cast(null as int64) as ref_race_seq
    ),
    ('podium_from_grid', '-', if(is_podium, grid_effective, null), null),
    ('win_streak', '-', if(is_win and win_streak >= 2, win_streak, null), null),
    ('podium_streak', '-', if(is_podium and podium_streak >= 2, podium_streak, null), null),
    ('points_streak', '-', if(is_points and points_streak >= 2, points_streak, null), null),
    -- Starts since the last win, this one included; back-to-back wins aren't a drought.
    (
      'win_drought', '-', if(is_win and start_number - prev_win_start > 1, start_number - prev_win_start, null),
      prev_win_race_seq
    ),
    ('first_win_start', '-', if(is_win and career_wins = 1, start_number, null), null),
    ('win_number', '-', if(is_win, career_wins, null), null),
    ('youngest_winner', '-', if(is_win, age_years, null), null),
    ('oldest_winner', '-', if(is_win, age_years, null), null),
    ('youngest_podium', '-', if(is_podium, age_years, null), null),
    ('oldest_podium', '-', if(is_podium, age_years, null), null),
    ('circuit_wins', circuit_id, if(is_win and circuit_wins >= 2, circuit_wins, null), null)
  ]) as f
  where f.value is not null
),

-- Nationalities: a drought is counted in championship races; a first win's value is the
-- nationality's races so far (nat_race_number). Home races are those in its own country it had
-- a driver in.
nat_race as (
  select
    dr.race_seq,
    dr.driver_nationality as nationality,
    logical_or(dr.is_win) as won,
    countif(dr.is_podium) as podiums,
    array_agg(if(dr.is_win, dr.driver_name, null) ignore nulls limit 1)[safe_offset(0)] as winner,
    logical_or(nc.country = dr.country) as at_home
  from dr
  left join {{ ref('nationality_countries') }} as nc on nc.nationality = dr.driver_nationality
  group by 1, 2
),

nat_numbered as (
  select
    *,
    row_number() over (partition by nationality order by race_seq) as nat_race_number,
    countif(at_home) over (partition by nationality order by race_seq rows unbounded preceding) as home_race_number
  from nat_race
),

nat_prev as (
  select
    *,
    last_value(if(won, race_seq, null) ignore nulls) over before as prev_win_race_seq,
    last_value(if(won, winner, null) ignore nulls) over before as prev_winner,
    last_value(if(won and at_home, home_race_number, null) ignore nulls) over before as prev_home_win_number,
    last_value(if(won and at_home, race_seq, null) ignore nulls) over before as prev_home_win_race_seq,
    last_value(if(won and at_home, winner, null) ignore nulls) over before as prev_home_winner
  from nat_numbered
  window before as (partition by nationality order by race_seq rows between unbounded preceding and 1 preceding)
),

nat_facts as (
  select
    race_seq,
    f.metric,
    '-' as scope,
    'nationality' as subject_type,
    nationality as subject_id,
    nationality as subject_name,
    f.driver_name,
    f.value,
    f.ref_race_seq,
    f.ref_driver
  from nat_prev
  cross join unnest([
    struct(
      'nationality_win_drought' as metric,
      if(won and (prev_win_race_seq is null or race_seq - prev_win_race_seq > 1),
        coalesce(race_seq - prev_win_race_seq, nat_race_number), null) as value,
      winner as driver_name, prev_win_race_seq as ref_race_seq, prev_winner as ref_driver
    ),
    (
      'home_win',
      if(won and at_home and (prev_home_win_number is null or home_race_number - prev_home_win_number > 1),
        home_race_number - coalesce(prev_home_win_number, 0), null),
      winner, prev_home_win_race_seq, prev_home_winner
    ),
    ('nationality_podium', if(podiums >= 2, podiums, null), null, null, null)
  ]) as f
  where f.value is not null
),

-- Constructors from every entry: driver_race keeps one car per driver in a shared drive.
con_race as (
  select
    ra.race_seq,
    re.constructor_id,
    any_value(re.constructor_name) as constructor_name,
    logical_or(re.position_text = '1') as won,
    logical_or(re.position_text = '1') and logical_or(re.position_text = '2') as one_two,
    array_agg(if(re.position_text = '1', re.driver_name, null) ignore nulls limit 1)[safe_offset(0)] as winner
  from {{ ref('stg_jolpica__results') }} as re
  join {{ ref('races') }} as ra using (season, round)
  where re.position_text != 'W'
  group by 1, 2
),

con_prev as (
  select
    *,
    row_number() over (partition by constructor_id order by race_seq) as con_race_number,
    last_value(if(won, race_seq, null) ignore nulls) over before as prev_win_race_seq,
    last_value(if(won, winner, null) ignore nulls) over before as prev_winner,
    last_value(if(one_two, race_seq, null) ignore nulls) over before as prev_one_two_race_seq,
    last_value(if(one_two, winner, null) ignore nulls) over before as prev_one_two_winner
  from con_race
  window before as (partition by constructor_id order by race_seq rows between unbounded preceding and 1 preceding)
),

con_numbered as (
  select
    c.*,
    p.con_race_number as prev_win_number,
    q.con_race_number as prev_one_two_number
  from con_prev as c
  left join con_prev as p on p.constructor_id = c.constructor_id and p.race_seq = c.prev_win_race_seq
  left join con_prev as q on q.constructor_id = c.constructor_id and q.race_seq = c.prev_one_two_race_seq
),

con_facts as (
  select
    race_seq,
    f.metric,
    '-' as scope,
    'constructor' as subject_type,
    constructor_id as subject_id,
    constructor_name as subject_name,
    winner as driver_name,
    f.value,
    f.ref_race_seq,
    f.ref_driver
  from con_numbered
  cross join unnest([
    struct(
      'constructor_win_drought' as metric,
      if(won and (prev_win_number is null or con_race_number - prev_win_number > 1),
        con_race_number - coalesce(prev_win_number, 0), null) as value,
      prev_win_race_seq as ref_race_seq, prev_winner as ref_driver
    ),
    (
      'constructor_one_two',
      if(one_two and (prev_one_two_number is null or con_race_number - prev_one_two_number > 1),
        con_race_number - coalesce(prev_one_two_number, 0), null),
      prev_one_two_race_seq, prev_one_two_winner
    )
  ]) as f
  where f.value is not null
),

facts as (
  select * from driver_facts
  union all
  select * from nat_facts
  union all
  select * from con_facts
)

select
  format('%d/%s/%s/%s/%s', f.race_seq, f.metric, f.scope, f.subject_type, f.subject_id) as fact_id,
  f.race_seq,
  r.season,
  r.round,
  f.metric,
  f.scope,
  f.subject_type,
  f.subject_id,
  f.subject_name,
  f.driver_name,
  cast(f.value as float64) as value,
  f.ref_race_seq,
  f.ref_driver
from facts as f
join {{ ref('races') }} as r using (race_seq)
