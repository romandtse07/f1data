{{ config(
    materialized='incremental',
    cluster_by=['session_key', 'driver_number'],
    on_schema_change='fail',
) }}
-- Each pass of a segment boundary per session, driver and lap, timed three ways
-- (f1data.multiviewer.track_position.crossing_times, via the crossing_times UDF: one call per driver-session).
-- Incremental: a run adds the sessions not in the table yet; --full-refresh redoes all.
-- --vars "{session_keys: [9472]}" limits a run to those sessions.

-- The car crosses s = 0 a little before the lap's date_start (track_position.md): a line
-- crossing up to line_lead_us early still counts toward the lap it starts.
{% set line_lead_us = 500000 %}

with sessions as (
  select distinct session_key, meeting_key
  from {{ source('openf1', 'location') }}
  where true
  {% if var('session_keys', []) %}
    and session_key in ({{ var('session_keys') | join(', ') }})
  {% endif %}
  {% if is_incremental() %}
    and session_key not in (select distinct session_key from {{ this }})
  {% endif %}
),

centerline as (
  select
    meeting_key,
    method,
    array_agg(x_m order by point) as cx,
    array_agg(y_m order by point) as cy,
    array_agg(s_m order by point) as cs,
    array_agg(heading_rad order by point) as ch,
    any_value(lap_length_m) as lap_length
  from {{ source('multiviewer', 'track_centerline') }}
  group by meeting_key, method
),

-- Segments tile the lap, so their starts are every boundary; the last end is the first start again.
boundaries as (
  select
    meeting_key,
    method,
    array_agg(distinct cast(start_m as float64) order by cast(start_m as float64)) as at_m
  from {{ source('multiviewer', 'track_segments') }}
  group by meeting_key, method
),

-- x = y = 0 is the matcher's "no position"; arrays can't hold nulls.
location as (
  select
    session_key,
    driver_number,
    array_agg(unix_micros(date) / 1e6 order by date) as t,
    array_agg(if(x is null or y is null, 0, x / 10) order by date) as x,
    array_agg(if(x is null or y is null, 0, y / 10) order by date) as y
  from {{ source('openf1', 'location') }}
  where session_key in (select session_key from sessions)
    and date is not null
    and driver_number is not null
  group by session_key, driver_number
),

car as (
  select
    session_key,
    driver_number,
    array_agg(unix_micros(date) / 1e6 order by date) as tc,
    array_agg(speed / 3.6 order by date) as speed
  from {{ source('openf1', 'car_data') }}
  where session_key in (select session_key from sessions)
    and date is not null
    and driver_number is not null
    and speed is not null
  group by session_key, driver_number
),

passes as (
  select
    s.session_key,
    s.meeting_key,
    loc.driver_number,
    c.method,
    {{ function('crossing_times') }}(
      loc.t, loc.x, loc.y,
      coalesce(car.tc, array<float64>[]), coalesce(car.speed, array<float64>[]),
      c.cx, c.cy, c.cs, c.ch, c.lap_length, b.at_m
    ) as passes
  from location as loc
  inner join sessions as s on s.session_key = loc.session_key
  inner join centerline as c on c.meeting_key = s.meeting_key
  inner join boundaries as b on b.meeting_key = c.meeting_key and b.method = c.method
  left join car on car.session_key = loc.session_key and car.driver_number = loc.driver_number
),

crossings as (
  select
    p.session_key,
    p.meeting_key,
    p.driver_number,
    p.method,
    x.at_m,
    timestamp_micros(cast(round(x.linear * 1e6) as int64)) as linear,
    timestamp_micros(cast(round(x.speed_fit * 1e6) as int64)) as speed_fit,
    timestamp_micros(cast(round(x.position_fit * 1e6) as int64)) as position_fit
  from passes as p
  cross join unnest(p.passes) as x
),

laps as (
  select
    session_key,
    driver_number,
    lap_number,
    date_start,
    coalesce(
      lead(date_start) over (partition by session_key, driver_number order by lap_number),
      timestamp_add(date_start, interval cast(lap_duration * 1e6 as int64) microsecond)
    ) as date_end
  from {{ ref('stg_openf1__laps') }}
  where date_start is not null
)

-- A pass outside every lap (before the start, after the flag) has no lap_number.
select
  c.session_key,
  c.meeting_key,
  c.driver_number,
  l.lap_number,
  c.method,
  c.at_m,
  c.linear,
  c.speed_fit,
  c.position_fit
from crossings as c
left join laps as l
  on l.session_key = c.session_key
  and l.driver_number = c.driver_number
  and timestamp_add(c.linear, interval if(c.at_m = 0, {{ line_lead_us }}, 0) microsecond) >= l.date_start
  and timestamp_add(c.linear, interval if(c.at_m = 0, {{ line_lead_us }}, 0) microsecond) < l.date_end
