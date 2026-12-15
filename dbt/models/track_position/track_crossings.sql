{{ config(
    materialized='incremental',
    incremental_strategy='insert_overwrite',
    partition_by={
      'field': 'session_key',
      'data_type': 'int64',
      'range': {
        'start': var('session_key_partitions')['start'],
        'end': var('session_key_partitions')['end'],
        'interval': 1,
      },
    },
    cluster_by=['driver_number'],
    on_schema_change='fail',
) }}
-- Each pass of a segment boundary per session, driver and lap, timed three ways
-- (f1data.multiviewer.track_position.crossing_times, via the crossing_times UDF: one call per driver-session).
-- Incremental: a run rebuilds the sessions track_crossings_sessions() picks. insert_overwrite
-- replaces their partitions (one per session_key) in a single MERGE, so a failed run changes nothing.
-- --vars "{session_keys: ...}" rebuilds exactly those sessions; --full-refresh redoes all.

-- track_crossings_sessions() reads these only at run time; declare them for dbt's graph.
-- depends_on: {{ source('openf1', 'sessions') }}, {{ source('openf1', 'laps') }}, {{ source('openf1', 'location') }}
-- depends_on: {{ source('openf1', 'car_data') }}, {{ source('multiviewer', 'track_centerline') }}, {{ source('multiviewer', 'track_segments') }}

-- A lap's own pass of s = 0 is one within this of its date_start: the outline's start is
-- a few metres off the timing line, and laps are far longer than this.
{% set line_match_us = 5000000 %}
{% set chosen = track_crossings_sessions(not is_incremental()) %}
{% set session_keys = chosen | map(attribute='session_key') | list %}
{% set meeting_keys = chosen | map(attribute='meeting_key') | list %}
{% set method = var('centerline_method') %}

with sessions as (
  {% if chosen %}
  select * from unnest([
    {%- for s in chosen %}
    struct({{ s.session_key }} as session_key, {{ s.meeting_key }} as meeting_key){{ ',' if not loop.last }}
    {%- endfor %}
  ])
  {% else %}
  select cast(null as int64) as session_key, cast(null as int64) as meeting_key
  limit 0
  {% endif %}
),

centerline as (
  select
    meeting_key,
    array_agg(x_m order by point) as cx,
    array_agg(y_m order by point) as cy,
    array_agg(s_m order by point) as cs,
    array_agg(heading_rad order by point) as ch,
    any_value(lap_length_m) as lap_length
  from {{ source('multiviewer', 'track_centerline') }}
  where method = '{{ method }}'
  group by meeting_key
),

-- Segments tile the lap, so their starts are every boundary; the last end is the first start again.
boundaries as (
  select
    meeting_key,
    array_agg(distinct cast(start_m as float64) order by cast(start_m as float64)) as at_m
  from {{ source('multiviewer', 'track_segments') }}
  where method = '{{ method }}'
  group by meeting_key
),

-- Exact duplicate rows dropped, so (t, x, y) is unique and the three arrays sort alike.
-- x = y = 0 is the matcher's "no position"; arrays can't hold nulls.
location as (
  select
    session_key,
    driver_number,
    array_agg(t order by t, x, y) as t,
    array_agg(x order by t, x, y) as x,
    array_agg(y order by t, x, y) as y
  from (
    select distinct
      session_key,
      driver_number,
      unix_micros(date) / 1e6 as t,
      if(x is null or y is null, 0, x / 10) as x,
      if(x is null or y is null, 0, y / 10) as y
    from {{ source('openf1', 'location') }}
    where {{ key_filter('session_key', session_keys) }}
      and date is not null
      and driver_number is not null
  )
  group by session_key, driver_number
),

car as (
  select
    session_key,
    driver_number,
    array_agg(tc order by tc, speed) as tc,
    array_agg(speed order by tc, speed) as speed
  from (
    select distinct
      session_key,
      driver_number,
      unix_micros(date) / 1e6 as tc,
      speed / 3.6 as speed
    from {{ source('openf1', 'car_data') }}
    where {{ key_filter('session_key', session_keys) }}
      and date is not null
      and driver_number is not null
      and speed is not null
  )
  group by session_key, driver_number
),

laps as (
  select session_key, driver_number, lap_number, date_start, lap_duration
  from {{ ref('stg_openf1__laps') }}
  where {{ key_filter('meeting_key', meeting_keys) }}
    and {{ key_filter('session_key', session_keys) }}
    and lap_number is not null
),

passes as (
  select
    loc.session_key,
    s.meeting_key,
    loc.driver_number,
    {{ function('crossing_times') }}(
      loc.t, loc.x, loc.y,
      coalesce(car.tc, array<float64>[]), coalesce(car.speed, array<float64>[]),
      c.cx, c.cy, c.cs, c.ch, c.lap_length, b.at_m
    ) as passes
  from location as loc
  inner join sessions as s on s.session_key = loc.session_key
  inner join centerline as c on c.meeting_key = s.meeting_key
  inner join boundaries as b on b.meeting_key = s.meeting_key
  left join car on car.session_key = loc.session_key and car.driver_number = loc.driver_number
),

crossings as (
  select
    p.session_key,
    p.meeting_key,
    p.driver_number,
    x.at_m,
    timestamp_micros(cast(round(x.linear * 1e6) as int64)) as linear,
    timestamp_micros(cast(round(x.speed_fit * 1e6) as int64)) as speed_fit,
    timestamp_micros(cast(round(x.position_fit * 1e6) as int64)) as position_fit
  from passes as p
  cross join unnest(p.passes) as x
),

-- A lap's own s = 0 pass: within line_match_us of its date_start, and each pass and each lap
-- paired at most once (nearest first both ways).
lap_lines as (
  select session_key, driver_number, lap_number, line_pass
  from (
    select
      l.session_key,
      l.driver_number,
      l.lap_number,
      c.linear as line_pass,
      row_number() over (
        partition by l.session_key, l.driver_number, l.lap_number
        order by abs(timestamp_diff(c.linear, l.date_start, microsecond))
      ) as nearest_for_lap,
      row_number() over (
        partition by c.session_key, c.driver_number, c.linear
        order by abs(timestamp_diff(c.linear, l.date_start, microsecond))
      ) as nearest_for_pass
    from laps as l
    inner join crossings as c
      on c.session_key = l.session_key
      and c.driver_number = l.driver_number
      and c.at_m = 0
      and abs(timestamp_diff(c.linear, l.date_start, microsecond)) <= {{ line_match_us }}
  )
  where nearest_for_lap = 1 and nearest_for_pass = 1
),

-- Each driver's s = 0 passes and last pass, to end a last lap that has no lap_duration.
driver_passes as (
  select
    session_key,
    driver_number,
    array_agg(if(at_m = 0, linear, null) ignore nulls order by linear) as line_passes,
    timestamp_add(max(linear), interval 1 microsecond) as after_last
  from crossings
  group by session_key, driver_number
),

-- A lap starts at its own s = 0 pass, else at its date_start. It ends where the next lap
-- (by number) starts; failing that, after its lap_duration; failing that (a last lap),
-- at the driver's next s = 0 pass or after their last pass. No date_start: no start, no passes.
lap_spans as (
  select
    l.session_key,
    l.driver_number,
    l.lap_number,
    coalesce(ll.line_pass, l.date_start) as lap_start,
    l.lap_duration
  from laps as l
  left join lap_lines as ll
    on ll.session_key = l.session_key
    and ll.driver_number = l.driver_number
    and ll.lap_number = l.lap_number
),

lap_ends as (
  select
    s.session_key,
    s.driver_number,
    s.lap_number,
    s.lap_start,
    coalesce(
      if(lead(s.lap_number) over w = s.lap_number + 1, lead(s.lap_start) over w, null),
      timestamp_add(s.lap_start, interval cast(s.lap_duration * 1e6 as int64) microsecond),
      (select min(p) from unnest(d.line_passes) as p where p > s.lap_start),
      d.after_last
    ) as lap_end
  from lap_spans as s
  inner join driver_passes as d on d.session_key = s.session_key and d.driver_number = s.driver_number
  where s.lap_start is not null
  window w as (partition by s.session_key, s.driver_number order by s.lap_number)
),

-- Passes of other boundaries go to the lap whose span holds them. An s = 0 pass belongs only
-- to the lap it starts (lap_lines), so no lap gets two and none is counted twice.
other_laps as (
  select c.session_key, c.driver_number, c.at_m, c.linear, e.lap_number
  from crossings as c
  inner join lap_ends as e
    on e.session_key = c.session_key
    and e.driver_number = c.driver_number
    and c.linear >= e.lap_start
    and c.linear < e.lap_end
  where c.at_m != 0
  -- Spans only overlap when a lap_duration overruns the next start; take the later lap.
  qualify row_number() over (
    partition by c.session_key, c.driver_number, cast(c.at_m as string), c.linear
    order by e.lap_number desc
  ) = 1
)

-- A pass outside every lap (before the start, after the flag) has no lap_number.
select
  c.session_key,
  c.meeting_key,
  c.driver_number,
  coalesce(ll.lap_number, o.lap_number) as lap_number,
  '{{ method }}' as method,
  c.at_m,
  c.linear,
  c.speed_fit,
  c.position_fit
from crossings as c
left join lap_lines as ll
  on c.at_m = 0
  and ll.session_key = c.session_key
  and ll.driver_number = c.driver_number
  and ll.line_pass = c.linear
left join other_laps as o
  on c.at_m != 0
  and o.session_key = c.session_key
  and o.driver_number = c.driver_number
  and o.at_m = c.at_m
  and o.linear = c.linear
