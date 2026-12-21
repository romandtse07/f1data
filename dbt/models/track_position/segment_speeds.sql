-- segment_times with the car's speed through each segment (car_data, wheel speed) and how far
-- the lap's speed_fit segments sum from its lap_duration: the model to aggregate over.
with runs as (
  select
    *,
    timestamp_add(entered_at, interval cast(linear_s * 1e6 as int64) microsecond) as exited_at
  from {{ ref('segment_times') }}
),

-- Each sample takes the last segment entered before it, by a sort rather than a range join:
-- it counts if it falls before that segment's end (a segment with no end isn't in runs).
events as (
  select
    session_key,
    driver_number,
    entered_at as event_at,
    0 as is_sample,
    struct(lap_number, segment, exited_at) as run,
    cast(null as int64) as speed
  from runs
  union all
  select
    session_key,
    driver_number,
    date,
    1,
    null,
    speed
  from {{ source('openf1', 'car_data') }}
  where session_key in (select distinct session_key from runs)
),

speeds as (
  select
    session_key,
    driver_number,
    run.lap_number,
    run.segment,
    min(speed) as min_kmh,
    max(speed) as max_kmh,
    count(*) as samples
  from (
    select
      *,
      last_value(run ignore nulls) over (
        partition by session_key, driver_number
        order by event_at, is_sample
        rows between unbounded preceding and current row
      ) as last_run
    from events
  )
  cross join unnest([last_run]) as run
  where is_sample = 1 and event_at <= run.exited_at
  group by 1, 2, 3, 4
),

-- A lap is checked only when every segment of it has a speed_fit time.
lap_checks as (
  select
    r.session_key,
    r.driver_number,
    r.lap_number,
    any_value(o.lap_duration) as lap_duration,
    if(
      count(r.speed_fit_s) = any_value(g.segments),
      sum(r.speed_fit_s) - any_value(o.lap_duration),
      null
    ) as lap_err_s
  from runs as r
  inner join (
    select meeting_key, count(*) as segments
    from {{ source('multiviewer', 'track_segments') }}
    where method = '{{ var('centerline_method') }}'
    group by 1
  ) as g using (meeting_key)
  inner join {{ ref('stg_openf1__laps') }} as o using (session_key, driver_number, lap_number)
  group by 1, 2, 3
)

select
  r.session_key,
  r.meeting_key,
  r.driver_number,
  r.lap_number,
  r.method,
  r.segment,
  r.kind,
  r.label,
  r.start_m,
  r.end_m,
  r.entered_at,
  r.linear_s,
  r.speed_fit_s,
  r.position_fit_s,
  (r.end_m - r.start_m) / r.speed_fit_s * 3.6 as mean_kmh,
  s.min_kmh,
  s.max_kmh,
  s.samples,
  c.lap_duration,
  c.lap_err_s,
  coalesce(abs(c.lap_err_s) <= {{ var('clean_lap_max_err_s') }}, false) as is_clean_lap
from runs as r
left join speeds as s using (session_key, driver_number, lap_number, segment)
left join lap_checks as c using (session_key, driver_number, lap_number)
