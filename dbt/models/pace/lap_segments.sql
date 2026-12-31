{{ config(cluster_by=['session_key', 'segment_key']) }}
-- A car through a corner or straight on a lap, one row each: its time and speeds, and the field's
-- time there. Against the field and not another team, so that any two teams can be compared: the gap
-- between them is the difference of theirs.
with segments as (
  select
    t.*,
    -- The next segment's entry speed, where that is this one's end.
    if(abs(timestamp_diff(
        lead(t.entered_at) over car,
        timestamp_add(t.entered_at, interval cast(t.linear_s * 1e6 as int64) microsecond),
        millisecond)) <= 1,
      lead(t.entry_kmh) over car, null) as exit_kmh,
    l.is_representative,
    -- A race's laps are compared on the same lap, so fuel cancels; elsewhere each car has one.
    if(s.session_type = 'Race', t.lap_number, 0) as compared_on
  from {{ ref('segment_times') }} as t
  join {{ ref('stg_openf1__sessions') }} as s using (session_key)
  join {{ ref('laps') }} as l using (session_key, driver_number, lap_number)
  where t.method = '{{ var('centerline_method') }}'
  window car as (partition by t.session_key, t.driver_number order by t.entered_at)
),

field as (
  select distinct
    session_key,
    segment,
    compared_on,
    if(count(speed_fit_s) over same >= {{ var('field_min_cars') }}, percentile_cont(speed_fit_s, 0.5) over same, null) as time_s,
    count(speed_fit_s) over same as cars,
    {%- for v in ['entry_kmh', 'min_kmh', 'max_kmh', 'exit_kmh'] %}
    if(count({{ v }}) over same >= {{ var('field_min_cars') }}, percentile_cont({{ v }}, 0.5) over same, null) as {{ v }}{{ ',' if not loop.last }}
    {%- endfor %}
  from segments
  where is_representative
  window same as (partition by session_key, segment, compared_on)
),

-- When each segment starts, by the better time where there is one: what time_s and the gaps go by.
crossings as (
  select
    session_key,
    driver_number,
    lap_number,
    segment,
    linear,
    coalesce(speed_fit, linear) as crossed_at
  from {{ ref('track_crossings') }}
  where method = '{{ var('centerline_method') }}'
),

-- The car on the road ahead as each segment starts, whatever lap it is on, as gaps_ahead has it for
-- races. Cars in the pit lane give no tow.
on_track as (
  select c.*
  from crossings as c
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

ahead as (
  select
    session_key,
    driver_number,
    lap_number,
    segment,
    linear,
    lag(driver_number) over road as ahead_driver_number,
    timestamp_diff(crossed_at, lag(crossed_at) over road, microsecond) / 1e6 as gap_ahead_s
  from on_track
  window road as (partition by session_key, segment order by crossed_at, driver_number)
)

select
  format('%d-%d-%d', t.session_key, t.driver_number, t.lap_number) as lap_key,
  format('%d-%d', t.session_key, t.driver_number) as entry_key,
  format('%d-%d', t.meeting_key, t.segment) as segment_key,
  t.session_key,
  t.entered_at,
  c.crossed_at,
  t.speed_fit_s as time_s,
  if(t.speed_fit_s is null, null, f.time_s) as field_time_s,
  t.speed_fit_s - f.time_s as vs_field_s,
  t.entry_kmh,
  t.min_kmh,
  t.max_kmh,
  t.exit_kmh,
  t.entry_kmh - f.entry_kmh as entry_vs_field_kmh,
  t.min_kmh - f.min_kmh as min_vs_field_kmh,
  t.max_kmh - f.max_kmh as max_vs_field_kmh,
  t.exit_kmh - f.exit_kmh as exit_vs_field_kmh,
  t.full_throttle_share,
  f.cars as field_cars,
  -- Null when nobody was ahead since the car's own last time round.
  if(a.ahead_driver_number != t.driver_number, a.ahead_driver_number, null) as ahead_driver_number,
  if(a.ahead_driver_number != t.driver_number, a.gap_ahead_s, null) as gap_ahead_s,
  if(a.session_key is null, null,
    coalesce(a.ahead_driver_number != t.driver_number and a.gap_ahead_s <= {{ var('traffic_gap_s') }}, false)) as is_following
from segments as t
left join field as f
  on f.session_key = t.session_key
  and f.segment = t.segment
  and f.compared_on = t.compared_on
left join crossings as c
  on c.session_key = t.session_key
  and c.driver_number = t.driver_number
  and c.lap_number = t.lap_number
  and c.segment = t.segment
  and c.linear = t.entered_at
left join ahead as a
  on a.session_key = t.session_key
  and a.driver_number = t.driver_number
  and a.lap_number = t.lap_number
  and a.segment = t.segment
  and a.linear = t.entered_at
