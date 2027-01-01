-- Time through each corner and straight per session, driver and lap: its end crossing
-- minus its start crossing, by each of track_crossings' methods; the car's speed through it
-- (car_data); and whether the lap's speed_fit segments sum to its lap_duration. For comparing laps.
with crossings as (
  select
    *,
    lead(linear) over (partition by session_key, driver_number, method, segment order by linear) as next_same
  from {{ ref('track_crossings') }}
  -- Timed at boundaries that have moved since, a segment's number can be another corner's.
  where session_key in (select session_key from {{ ref('session_boundaries') }} where is_current)
),

-- A boundary crossed again within a lap (a spin, a re-crossing) keeps its last entry: the run
-- through the segment starts there. Chosen before its end is looked for, so a missing end
-- leaves the segment out rather than falling back to an earlier run.
entries as (
  select *
  from crossings
  where lap_number is not null
  qualify row_number() over (
    partition by session_key, driver_number, lap_number, method, segment
    order by linear desc
  ) = 1
),

-- A segment ends where the next one starts; the last one at the next lap's segment 1 (s = 0).
segments as (
  select
    t.meeting_key,
    t.method,
    t.segment,
    t.kind,
    t.label,
    n.name as corner_name,
    t.start_m,
    t.end_m,
    if(t.end_m >= t.lap_length_m, 1, t.segment + 1) as end_segment
  from {{ source('track', 'segments') }} as t
  left join {{ ref('corner_names') }} as n
    on n.circuit_key = t.circuit_key
    and n.corner_number = t.corner_number
    and coalesce(n.corner_letter, '') = coalesce(t.corner_letter, '')
    and t.layout_year between n.first_layout_year and coalesce(n.last_layout_year, 9999)
  where t.method = '{{ var('centerline_method') }}'
),

runs as (
  -- The end is the first pass of the end boundary after the start, and no later than the
  -- start boundary's next pass: a missed end pass leaves the segment out, not a lap long.
  -- By time, not lap_number, so the last lap's closing pass counts even outside every lap.
  select
    s.session_key,
    s.meeting_key,
    s.driver_number,
    s.lap_number,
    s.method,
    g.segment,
    g.kind,
    g.label,
    g.corner_name,
    g.start_m,
    g.end_m,
    s.linear as entered_at,
    timestamp_diff(e.linear, s.linear, microsecond) / 1e6 as linear_s,
    timestamp_diff(e.speed_fit, s.speed_fit, microsecond) / 1e6 as speed_fit_s,
    timestamp_diff(e.position_fit, s.position_fit, microsecond) / 1e6 as position_fit_s
  from entries as s
  inner join segments as g
    on g.meeting_key = s.meeting_key
    and g.method = s.method
    and g.segment = s.segment
  inner join crossings as e
    on e.session_key = s.session_key
    and e.driver_number = s.driver_number
    and e.method = s.method
    and e.segment = g.end_segment
    and e.linear > s.linear
    and (s.next_same is null or e.linear <= s.next_same)
  qualify row_number() over (
    partition by s.session_key, s.driver_number, s.method, g.segment, s.linear
    order by e.linear
  ) = 1
),

-- Each sample takes the last segment entered before it, by a sort rather than a range join:
-- it counts if it falls before that segment's end (a segment with no end isn't in runs).
events as (
  select
    session_key,
    driver_number,
    entered_at as event_at,
    0 as is_sample,
    struct(
      lap_number,
      segment,
      timestamp_add(entered_at, interval cast(linear_s * 1e6 as int64) microsecond) as exited_at
    ) as run,
    cast(null as int64) as speed,
    cast(null as int64) as throttle
  from runs
  union all
  select
    session_key,
    driver_number,
    date,
    1,
    null,
    speed,
    throttle
  from {{ source('openf1', 'car_data') }}
  where session_key in (select distinct session_key from runs)
),

sampled as (
  select
    *,
    last_value(run ignore nulls) over before as last_run,
    last_value(if(is_sample = 1, struct(event_at, speed), null) ignore nulls) over before as sample_before,
    first_value(if(is_sample = 1, struct(event_at, speed), null) ignore nulls) over after as sample_after
  from events
  window
    before as (
      partition by session_key, driver_number order by event_at, is_sample
      rows between unbounded preceding and current row
    ),
    after as (
      partition by session_key, driver_number order by event_at, is_sample
      rows between current row and unbounded following
    )
),

speeds as (
  select
    session_key,
    driver_number,
    last_run.lap_number,
    last_run.segment,
    min(speed) as min_kmh,
    max(speed) as max_kmh,
    avg(if(throttle >= {{ var('full_throttle_min') }}, 1, 0)) as full_throttle_share,
    count(*) as samples
  from sampled
  where is_sample = 1 and event_at <= last_run.exited_at
  group by 1, 2, 3, 4
),

-- The speed at the boundary itself, between the samples either side of it.
entry_speeds as (
  select
    session_key,
    driver_number,
    run.lap_number,
    run.segment,
    sample_before.speed + (sample_after.speed - sample_before.speed) * coalesce(safe_divide(
      timestamp_diff(event_at, sample_before.event_at, millisecond),
      timestamp_diff(sample_after.event_at, sample_before.event_at, millisecond)
    ), 0) as entry_kmh
  from sampled
  where is_sample = 0
    and timestamp_diff(sample_after.event_at, sample_before.event_at, millisecond) <= 1000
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
    from {{ source('track', 'segments') }}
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
  r.corner_name,
  r.start_m,
  r.end_m,
  r.entered_at,
  r.linear_s,
  r.speed_fit_s,
  r.position_fit_s,
  safe_divide(r.end_m - r.start_m, r.speed_fit_s) * 3.6 as mean_kmh,
  s.min_kmh,
  s.max_kmh,
  e.entry_kmh,
  s.full_throttle_share,
  s.samples,
  c.lap_duration,
  c.lap_err_s,
  coalesce(abs(c.lap_err_s) <= {{ var('clean_lap_max_err_s') }}, false) as is_clean_lap
from runs as r
left join speeds as s using (session_key, driver_number, lap_number, segment)
left join entry_speeds as e using (session_key, driver_number, lap_number, segment)
left join lap_checks as c using (session_key, driver_number, lap_number)
