-- Where two cars' order changed on track, from their segment crossings (track_crossings). Cars are
-- compared at the same race distance (lap and boundary), so lapped cars come out right. Only points
-- where they are more than swap_clear_s apart count: closer, the crossings can't tell. Still noisy
-- on its own (one badly placed car swaps with everyone near it): use it to say where a pass known
-- from another source happened, not that there was one.
with crossings as (
  select
    c.session_key,
    c.driver_number,
    c.lap_number,
    c.segment,
    max(coalesce(c.speed_fit, c.linear)) as crossed_at
  from {{ ref('track_crossings') }} as c
  join {{ ref('stg_openf1__sessions') }} as s using (session_key)
  join {{ ref('session_quality') }} as q using (session_key)
  where s.session_type = 'Race'
    and q.grade != 'unusable'
    and c.lap_number is not null
  group by 1, 2, 3, 4
  union all
  -- The grid, as a point before lap 1's first: a second a place, only for the order.
  select session_key, driver_number, 1, 0, timestamp_add(started_at, interval grid_position second)
  from {{ ref('race_ends') }}
),

pairs as (
  select
    a.session_key,
    a.driver_number as car_a,
    b.driver_number as car_b,
    a.lap_number,
    a.segment,
    greatest(a.crossed_at, b.crossed_at) as both_at,
    timestamp_diff(a.crossed_at, b.crossed_at, microsecond) / 1e6 as gap_s,
    -- Boundaries since the start, by number: one with no crossing still counts.
    a.lap_number * max(a.segment) over (partition by a.session_key) + a.segment as point
  from crossings as a
  join crossings as b
    on b.session_key = a.session_key
    and b.lap_number = a.lap_number
    and b.segment = a.segment
    and b.driver_number > a.driver_number
),

clear as (
  select
    *,
    lag(gap_s) over w as gap_before_s,
    lag(both_at) over w as before_at,
    lag(point) over w as point_before,
    lag(segment) over w as segment_before
  from pairs
  where abs(gap_s) >= {{ var('swap_clear_s') }}
  window w as (partition by session_key, car_a, car_b order by lap_number, segment)
)

select
  session_key,
  if(gap_s < 0, car_a, car_b) as passing_driver_number,
  if(gap_s < 0, car_b, car_a) as passed_driver_number,
  before_at,
  both_at as after_at,
  -- The segment that starts at the last point the passed car was still ahead; from the grid, the first.
  greatest(segment_before, 1) as segment,
  -- How many segments the pass could have been in; 1 is that one.
  point - point_before as segments_spanned
from clear
where sign(gap_s) != sign(gap_before_s)
