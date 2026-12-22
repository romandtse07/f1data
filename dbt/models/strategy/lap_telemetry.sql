-- Per driver lap of races and practice, how it was driven, from car_data samples (a few a
-- second): the share flat out, the share lifting and coasting at speed, the share braking. A
-- driver saving tyres or energy lifts earlier: coast_share up, full_throttle_share down.
-- Samples take the lap of the last lap start before them (a window, not a range join, which
-- BigQuery runs slowly), and only count while that lap lasts.
with laps as (
  select
    l.session_key,
    l.driver_number,
    l.lap_number,
    l.date_start,
    timestamp_add(l.date_start, interval cast(l.lap_duration * 1e6 as int64) microsecond) as date_end
  from {{ ref('stg_openf1__laps') }} as l
  join {{ ref('stg_openf1__sessions') }} as s using (session_key)
  -- Testing days are session_type 'Practice' too, named 'Day 1' and so on.
  where (s.session_type = 'Race' or (s.session_type = 'Practice' and s.session_name like 'Practice%'))
    and l.date_start is not null
    and l.lap_duration is not null
),

events as (
  select
    session_key, driver_number, date_start as date, 0 as ord, lap_number, date_end,
    cast(null as int64) as throttle, cast(null as int64) as brake, cast(null as int64) as speed
  from laps
  union all
  select
    c.session_key, c.driver_number, c.date, 1, null, null, c.throttle, c.brake, c.speed
  from {{ source('openf1', 'car_data') }} as c
  where c.session_key in (select session_key from laps)
),

assigned as (
  select
    *,
    last_value(lap_number ignore nulls) over w as lap,
    last_value(date_end ignore nulls) over w as lap_end
  from events
  window w as (partition by session_key, driver_number order by date, ord rows unbounded preceding)
)

select
  session_key,
  driver_number,
  lap as lap_number,
  count(*) as samples,
  avg(if(throttle >= {{ var('full_throttle_min') }}, 1, 0)) as full_throttle_share,
  avg(if(throttle <= {{ var('coast_throttle_max') }} and brake = 0
    and speed >= {{ var('coast_min_kmh') }}, 1, 0)) as coast_share,
  avg(if(brake > 0, 1, 0)) as brake_share,
  max(speed) as max_kmh
from assigned
where ord = 1 and lap is not null and date < lap_end
group by 1, 2, 3
