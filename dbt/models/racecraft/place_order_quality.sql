-- How far to trust the running order behind each race and sprint's changes of place, two ways. Against
-- the feed: each car's place as it starts a lap, from the grid and position_changes, against OpenF1's
-- running order, which the models take only the grid from. Replayed: every two cars' order against the
-- order they crossed the line in, each lap and at the finish; not wholly independent, as
-- inferred_changes fills gaps from the same crossings.
with moves as (
  select session_key, passing_driver_number as driver_number, changed_at, 1 as gained
  from {{ ref('position_changes') }}
  union all
  select session_key, passed_driver_number, changed_at, -1
  from {{ ref('position_changes') }}
),

-- A little into the lap: the feed can be late.
points as (
  select l.session_key, l.driver_number, l.lap_number, e.grid_position,
    timestamp_add(l.date_start, interval {{ var('feed_late_s') }} second) as checked_at
  from {{ ref('stg_openf1__laps') }} as l
  join {{ ref('race_ends') }} as e using (session_key, driver_number)
  where l.lap_number > 1 and l.date_start is not null
),

places as (
  select p.session_key, p.driver_number, p.lap_number, p.checked_at,
    p.grid_position - coalesce(sum(m.gained), 0) as place
  from points as p
  left join moves as m
    on m.session_key = p.session_key and m.driver_number = p.driver_number and m.changed_at <= p.checked_at
  group by p.session_key, p.driver_number, p.lap_number, p.checked_at, p.grid_position
),

compared as (
  select p.session_key, p.place, f.position
  from places as p
  join {{ ref('stg_openf1__position') }} as f
    on f.session_key = p.session_key and f.driver_number = p.driver_number and f.date <= p.checked_at
  qualify row_number() over (partition by p.session_key, p.driver_number, p.lap_number order by f.date desc) = 1
),

against_feed as (
  select session_key, count(*) as places_checked, countif(place != position) / count(*) as wrong_place_share
  from compared
  group by 1
),

line as (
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
),

against_line as (
  select session_key, count(*) as pairs_checked, countif(a_ahead != a_ahead_replayed) / count(*) as wrong_order_share
  from replayed
  group by 1
)

select
  session_key,
  f.places_checked,
  f.wrong_place_share,
  l.pairs_checked,
  l.wrong_order_share,
  coalesce(f.wrong_place_share > {{ var('places_max_wrong_share') }}, false)
    or coalesce(l.wrong_order_share > {{ var('replay_max_wrong_share') }}, false) as is_order_doubtful
from against_feed as f
full join against_line as l using (session_key)
