{{ config(severity='warn', meta={'dimension': 'consistency'}) }}
-- Plays position_changes back from the grid and compares every two cars' order with the order they
-- crossed the line in, each lap and at the finish. A race listed here has too many pairs wrong to
-- trust its changes. Not wholly independent: inferred_changes fills gaps from the same crossings.
with line as (
  select l.session_key, l.driver_number, l.lap_number, l.date_start as crossed_at
  from {{ ref('stg_openf1__laps') }} as l
  where l.lap_number >= 2 and l.date_start is not null
  union all
  select session_key, driver_number, lap_number + 1,
    timestamp_add(date_start, interval cast(lap_duration * 1000 as int64) millisecond)
  from {{ ref('stg_openf1__laps') }}
  where date_start is not null and lap_duration is not null
  qualify lap_number = max(lap_number) over (partition by session_key, driver_number)
),

cars as (
  select l.*, g.grid_position
  from line as l
  join {{ ref('race_ends') }} as g using (session_key, driver_number)
),

pairs as (
  select
    a.session_key,
    a.driver_number as car_a,
    b.driver_number as car_b,
    a.lap_number,
    a.crossed_at < b.crossed_at as a_ahead,
    a.grid_position < b.grid_position as a_ahead_on_grid,
    -- The feed can be a few seconds late.
    timestamp_add(greatest(a.crossed_at, b.crossed_at), interval 5 second) as both_at
  from cars as a
  join cars as b
    on b.session_key = a.session_key
    and b.lap_number = a.lap_number
    and b.driver_number > a.driver_number
    and b.crossed_at != a.crossed_at
),

changes as (
  select
    session_key,
    least(passing_driver_number, passed_driver_number) as car_a,
    greatest(passing_driver_number, passed_driver_number) as car_b,
    changed_at,
    passing_driver_number < passed_driver_number as a_passed
  from {{ ref('position_changes') }}
  -- What the stewards decided at or after the finish isn't in the order on the road.
  where sub_reason not in ('penalty_at_finish', 'disqualified')
),

replayed as (
  select
    p.session_key,
    p.car_a,
    p.car_b,
    p.lap_number,
    any_value(p.a_ahead) as a_ahead,
    coalesce(
      array_agg(if(c.changed_at <= p.both_at, c.a_passed, null) ignore nulls order by c.changed_at desc limit 1)[safe_offset(0)],
      any_value(p.a_ahead_on_grid)
    ) as a_ahead_replayed
  from pairs as p
  left join changes as c using (session_key, car_a, car_b)
  group by 1, 2, 3, 4
)

select
  session_key,
  count(*) as pair_laps,
  countif(a_ahead != a_ahead_replayed) as wrong,
  countif(a_ahead != a_ahead_replayed) / count(*) as wrong_share
from replayed
group by 1
having wrong_share > {{ var('replay_max_wrong_share') }}
