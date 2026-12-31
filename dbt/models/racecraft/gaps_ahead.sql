-- The car on the road ahead at every segment boundary of every session, whatever lap it is on,
-- and the time to it: finer than OpenF1's intervals, which go by race position. Cars in the pit
-- lane are left out. No row in a session whose positions are unusable (session_quality).
with crossings as (
  select
    c.session_key,
    c.meeting_key,
    c.driver_number,
    c.lap_number,
    s.session_type,
    c.segment,
    coalesce(c.speed_fit, c.linear) as crossed_at
  from {{ ref('track_crossings') }} as c
  join {{ ref('stg_openf1__sessions') }} as s using (session_key)
  join {{ ref('session_quality') }} as q using (session_key)
  where q.grade != 'unusable'
    and not exists (
      select 1 from {{ ref('pit_stops') }} as p
      where p.session_key = c.session_key
        and p.driver_number = c.driver_number
        and c.linear between
          timestamp_sub(p.date, interval cast(coalesce(p.lane_duration, {{ var('pit_lane_default_s') }}) * 1000 as int64) millisecond)
          and p.date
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
    countif(gap_s is null or gap_s > {{ var('close_gap_s') }} or ahead_lap_number is distinct from lap_number) over (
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
  -- Cars on the same lap in a row mean something only when racing.
  if(session_type = 'Race', train_position, null) as train_position,
  if(session_type = 'Race', train_size, null) as train_size
from trains
-- The car itself, a lap ago: nobody between. A lap we can't number still counts as a car ahead.
where ahead_driver_number != driver_number
  and lap_number is not null
