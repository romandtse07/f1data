-- Each pass of a segment boundary per session, driver and lap, timed three ways, from
-- track_crossings_raw (the crossing_times UDF's stored output): this only assigns laps, so it's
-- rebuilt whole each run and never calls the UDF.

-- A lap's own pass of s = 0 is one within this of its date_start: the outline's start is
-- a few metres off the timing line, and laps are far longer than this.
{% set line_match_us = 5000000 %}

with crossings as (
  select
    r.session_key,
    r.meeting_key,
    r.driver_number,
    r.method,
    x.boundary,
    x.at_m,
    timestamp_micros(cast(round(x.linear * 1e6) as int64)) as linear,
    timestamp_micros(cast(round(x.speed_fit * 1e6) as int64)) as speed_fit,
    timestamp_micros(cast(round(x.position_fit * 1e6) as int64)) as position_fit
  from {{ ref('track_crossings_raw') }} as r
  cross join unnest(r.passes) as x
  where r.method = '{{ var('centerline_method') }}'
),

laps as (
  select session_key, driver_number, lap_number, date_start, lap_duration
  from {{ ref('stg_openf1__laps') }}
  where lap_number is not null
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
  select c.session_key, c.driver_number, c.boundary, c.linear, e.lap_number
  from crossings as c
  inner join lap_ends as e
    on e.session_key = c.session_key
    and e.driver_number = c.driver_number
    and c.linear >= e.lap_start
    and c.linear < e.lap_end
  where c.at_m != 0
  -- Spans only overlap when a lap_duration overruns the next start; take the later lap.
  qualify row_number() over (
    partition by c.session_key, c.driver_number, c.boundary, c.linear
    order by e.lap_number desc
  ) = 1
)

-- A pass outside every lap (before the start, after the flag) has no lap_number.
select
  c.session_key,
  c.meeting_key,
  c.driver_number,
  coalesce(ll.lap_number, o.lap_number) as lap_number,
  c.method,
  c.boundary,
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
  and o.boundary = c.boundary
  and o.linear = c.linear
