{{ config(
    materialized='incremental',
    cluster_by=['session_key', 'driver_number'],
    on_schema_change='fail',
    pre_hook="{{ track_crossings_clear_sessions() }}",
) }}
-- Each pass of a segment boundary per session, driver and lap, timed three ways
-- (f1data.multiviewer.track_position.crossing_times, via the crossing_times UDF: one call per driver-session).
-- Incremental: a run rebuilds the sessions track_crossings_sessions() picks (new ones, and
-- ones built before their laps or car_data landed), replacing their rows.
-- --vars "{session_keys: [...]}" rebuilds exactly those sessions; --full-refresh redoes all.

-- A lap's own pass of s = 0 is the one within this of its date_start: the outline's
-- start is a few metres off the timing line, and laps are far longer than this.
{% set line_match_us = 5000000 %}
{% set sessions = track_crossings_sessions() %}

with centerline as (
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

-- One array of structs per driver, so t, x and y stay aligned; exact duplicate rows dropped.
-- x = y = 0 is the matcher's "no position"; arrays can't hold nulls.
location as (
  select
    session_key,
    any_value(meeting_key) as meeting_key,
    driver_number,
    array_agg(struct(t, x, y) order by t, x, y) as samples
  from (
    select distinct
      session_key,
      meeting_key,
      driver_number,
      unix_micros(date) / 1e6 as t,
      if(x is null or y is null, 0, x / 10) as x,
      if(x is null or y is null, 0, y / 10) as y
    from {{ source('openf1', 'location') }}
    where {{ session_filter(sessions) }}
      and date is not null
      and driver_number is not null
  )
  group by session_key, driver_number
),

car as (
  select
    session_key,
    driver_number,
    array_agg(struct(tc, speed) order by tc, speed) as samples
  from (
    select distinct
      session_key,
      driver_number,
      unix_micros(date) / 1e6 as tc,
      speed / 3.6 as speed
    from {{ source('openf1', 'car_data') }}
    where {{ session_filter(sessions) }}
      and date is not null
      and driver_number is not null
      and speed is not null
  )
  group by session_key, driver_number
),

laps as (
  select session_key, driver_number, lap_number, date_start, lap_duration
  from {{ ref('stg_openf1__laps') }}
  where {{ session_filter(sessions) }}
    and lap_number is not null
),

passes as (
  select
    loc.session_key,
    loc.meeting_key,
    loc.driver_number,
    c.method,
    car.samples is not null as has_car_data,
    lap_drivers.driver_number is not null as has_laps,
    {{ function('crossing_times') }}(
      array(select p.t from unnest(loc.samples) as p with offset as i order by i),
      array(select p.x from unnest(loc.samples) as p with offset as i order by i),
      array(select p.y from unnest(loc.samples) as p with offset as i order by i),
      array(select p.tc from unnest(car.samples) as p with offset as i order by i),
      array(select p.speed from unnest(car.samples) as p with offset as i order by i),
      c.cx, c.cy, c.cs, c.ch, c.lap_length, b.at_m
    ) as passes
  from location as loc
  inner join centerline as c on c.meeting_key = loc.meeting_key
  inner join boundaries as b on b.meeting_key = c.meeting_key and b.method = c.method
  left join car on car.session_key = loc.session_key and car.driver_number = loc.driver_number
  left join (select distinct session_key, driver_number from laps) as lap_drivers
    on lap_drivers.session_key = loc.session_key and lap_drivers.driver_number = loc.driver_number
),

crossings as (
  select
    p.session_key,
    p.meeting_key,
    p.driver_number,
    p.method,
    p.has_laps,
    p.has_car_data,
    x.at_m,
    timestamp_micros(cast(round(x.linear * 1e6) as int64)) as linear,
    timestamp_micros(cast(round(x.speed_fit * 1e6) as int64)) as speed_fit,
    timestamp_micros(cast(round(x.position_fit * 1e6) as int64)) as position_fit
  from passes as p
  cross join unnest(p.passes) as x
),

-- Each lap's own pass of s = 0: the nearest to its date_start, within line_match_us.
lap_lines as (
  select
    l.session_key,
    l.driver_number,
    c.method,
    l.lap_number,
    c.linear as line_pass
  from laps as l
  inner join crossings as c
    on c.session_key = l.session_key
    and c.driver_number = l.driver_number
    and c.at_m = 0
    and abs(timestamp_diff(c.linear, l.date_start, microsecond)) <= {{ line_match_us }}
  qualify row_number() over (
    partition by l.session_key, l.driver_number, c.method, l.lap_number
    order by abs(timestamp_diff(c.linear, l.date_start, microsecond))
  ) = 1
),

-- Where each lap starts on our own clock: its s = 0 pass if it has one, else its
-- date_start (with no s = 0 pass near, there's none to misplace).
lap_starts as (
  select
    l.session_key,
    l.driver_number,
    m.method,
    l.lap_number,
    l.lap_duration,
    coalesce(ll.line_pass, l.date_start) as lap_start
  from laps as l
  inner join (select distinct session_key, driver_number, method from crossings) as m
    on m.session_key = l.session_key and m.driver_number = l.driver_number
  left join lap_lines as ll
    on ll.session_key = l.session_key
    and ll.driver_number = l.driver_number
    and ll.method = m.method
    and ll.lap_number = l.lap_number
),

-- A lap ends where the next lap (by number) starts; if that one has no start, after its
-- own lap_duration. A lap with no date_start gets no passes.
lap_spans as (
  select
    session_key,
    driver_number,
    method,
    lap_number,
    lap_start,
    coalesce(
      if(lead(lap_number) over w = lap_number + 1, lead(lap_start) over w, null),
      timestamp_add(lap_start, interval cast(lap_duration * 1e6 as int64) microsecond)
    ) as lap_end
  from lap_starts
  window w as (partition by session_key, driver_number, method order by lap_number)
)

-- A pass outside every lap (before the start, after the flag) has no lap_number.
select
  c.session_key,
  c.meeting_key,
  c.driver_number,
  s.lap_number,
  c.method,
  c.at_m,
  c.linear,
  c.speed_fit,
  c.position_fit,
  c.has_laps,
  c.has_car_data
from crossings as c
left join lap_spans as s
  on s.session_key = c.session_key
  and s.driver_number = c.driver_number
  and s.method = c.method
  and c.linear >= s.lap_start
  and c.linear < s.lap_end
-- Spans only overlap when lap_duration overruns the next start; take the later lap.
qualify row_number() over (
  partition by c.session_key, c.driver_number, c.method, c.at_m, c.linear
  order by s.lap_number desc
) = 1
