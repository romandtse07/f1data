-- The car on the road ahead at every segment boundary of a race or sprint, whatever lap it is on,
-- and the time to it: finer than OpenF1's intervals, which go by race position. Cars in the pit
-- lane are left out. No row in a session whose positions are unusable (session_quality).
with crossings as (
  select
    c.session_key,
    c.meeting_key,
    c.driver_number,
    c.lap_number,
    c.segment,
    coalesce(c.speed_fit, c.linear) as crossed_at
  from {{ ref('track_crossings') }} as c
  join {{ ref('stg_openf1__sessions') }} as s using (session_key)
  join {{ ref('session_quality') }} as q using (session_key)
  where s.session_type = 'Race'
    and q.grade != 'unusable'
    and c.lap_number is not null
    and not exists (
      select 1 from {{ ref('pit_visits') }} as v
      where v.session_key = c.session_key
        and v.driver_number = c.driver_number
        and c.linear between v.lane_in and v.lane_out
    )
),

ordered as (
  select
    *,
    lag(driver_number) over w as ahead_driver_number,
    lag(lap_number) over w as ahead_lap_number,
    timestamp_diff(crossed_at, lag(crossed_at) over w, microsecond) / 1e6 as gap_s
  from crossings
  window w as (partition by session_key, segment order by crossed_at, driver_number)
),

-- A train: cars on the same lap, each within close_gap_s of the next, by a count of the breaks
-- before each.
linked as (
  select
    *,
    countif(gap_s is null or gap_s > {{ var('close_gap_s') }} or ahead_lap_number != lap_number) over (
      partition by session_key, segment order by crossed_at, driver_number
    ) as train
  from ordered
),

trains as (
  select
    * except (train),
    row_number() over (partition by session_key, segment, train order by crossed_at, driver_number) as train_position,
    count(*) over (partition by session_key, segment, train) as train_size
  from linked
)

select
  session_key,
  meeting_key,
  driver_number,
  lap_number,
  segment,
  crossed_at,
  ahead_driver_number,
  ahead_lap_number,
  gap_s,
  train_position,
  train_size
from trains
-- The car itself, a lap ago: nobody between.
where ahead_driver_number != driver_number
