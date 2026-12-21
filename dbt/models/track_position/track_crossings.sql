-- Each pass of a segment boundary per session, driver and lap, timed three ways. The passes
-- come from bronze_multiviewer.track_crossings (computed in Airflow); this assigns laps.

-- A lap's own pass of s = 0 is one within this of its date_start: the outline's start is
-- a few metres off the timing line, and laps are far longer than this.
{% set line_match_us = 5000000 %}
-- No car comes round again quicker than min_lap_us: a drop of at most jitter_segments within it
-- is a spin, and a drop within it of the last one a re-crossing of the line (or a position that
-- jumped where the track runs close to itself), not a time round. Laps take 50 s and more.
{% set jitter_segments = 2 %}
{% set min_lap_us = 45000000 %}

with recursive crossings as (
  select session_key, meeting_key, driver_number, method, segment, at_m, linear, speed_fit, position_fit
  from {{ source('multiviewer', 'track_crossings') }}
  where method = '{{ var('centerline_method') }}'
),

laps as (
  select session_key, driver_number, lap_number, date_start, lap_duration
  from {{ ref('stg_openf1__laps') }}
  where lap_number is not null
),

-- A lap's own s = 0 pass: within line_match_us of its date_start, and each pass and each lap
-- paired at most once (nearest first both ways).
lap_lines_by_date as (
  select session_key, driver_number, lap_number, line_pass
  from (
    select
      l.session_key,
      l.driver_number,
      l.lap_number,
      c.linear as line_pass,
      row_number() over (
        partition by l.session_key, l.driver_number, l.lap_number
        order by abs(timestamp_diff(c.linear, l.date_start, microsecond)), c.linear
      ) as nearest_for_lap,
      row_number() over (
        partition by c.session_key, c.driver_number, c.linear
        order by abs(timestamp_diff(c.linear, l.date_start, microsecond)), l.lap_number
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

-- A lap whose date_start is off (OpenF1 sometimes has it minutes late) starts where the lap
-- before ended: that lap's own s = 0 pass plus its lap_duration, if an unclaimed s = 0 pass
-- is within line_match_us of it. Only after a lap matched by date: two off in a row are rare.
lap_lines_by_previous as (
  select session_key, driver_number, lap_number, line_pass
  from (
    select
      l.session_key,
      l.driver_number,
      l.lap_number,
      c.linear as line_pass,
      row_number() over (
        partition by l.session_key, l.driver_number, l.lap_number
        order by abs(timestamp_diff(c.linear, p.expected, microsecond)), c.linear
      ) as nearest_for_lap,
      row_number() over (
        partition by c.session_key, c.driver_number, c.linear
        order by abs(timestamp_diff(c.linear, p.expected, microsecond)), l.lap_number
      ) as nearest_for_pass
    from laps as l
    inner join (
      select
        b.session_key,
        b.driver_number,
        b.lap_number + 1 as lap_number,
        timestamp_add(b.line_pass, interval cast(pl.lap_duration * 1e6 as int64) microsecond) as expected
      from lap_lines_by_date as b
      inner join laps as pl using (session_key, driver_number, lap_number)
      where pl.lap_duration is not null
    ) as p using (session_key, driver_number, lap_number)
    inner join crossings as c
      on c.session_key = l.session_key
      and c.driver_number = l.driver_number
      and c.at_m = 0
      and abs(timestamp_diff(c.linear, p.expected, microsecond)) <= {{ line_match_us }}
    where not exists (
      select 1 from lap_lines_by_date as d
      where d.session_key = l.session_key and d.driver_number = l.driver_number
        and (d.lap_number = l.lap_number or d.line_pass = c.linear)
    )
  )
  where nearest_for_lap = 1 and nearest_for_pass = 1
),

lap_lines as (
  select * from lap_lines_by_date
  union all
  select * from lap_lines_by_previous
),

-- A drop: a pass whose segment isn't past the previous pass's, so the car may have come round
-- again, by the line or not (through the pit lane, or rejoining from the pits).
drops as (
  select session_key, driver_number, linear, prev_pass
  from (
    select
      session_key,
      driver_number,
      linear,
      segment,
      lag(segment) over w as prev_segment,
      lag(linear) over w as prev_pass
    from crossings
    window w as (partition by session_key, driver_number order by linear, segment)
  )
  where segment <= prev_segment
    and not (
      prev_segment - segment <= {{ jitter_segments }}
      and timestamp_diff(linear, prev_pass, microsecond) < {{ min_lap_us }}
    )
),

-- A wrap: a drop at least min_lap_us after the last wrap. Drops each within min_lap_us of the
-- one before make a run; the first of a run is a wrap, and each wrap points to the first drop of
-- its run at least min_lap_us after it, the next wrap.
drop_runs as (
  select
    *,
    countif(starts_run) over (partition by session_key, driver_number order by linear) as run
  from (
    select
      session_key,
      driver_number,
      linear,
      prev_pass,
      coalesce(timestamp_diff(linear, lag(linear) over w, microsecond) >= {{ min_lap_us }}, true) as starts_run
    from drops
    window w as (partition by session_key, driver_number order by linear)
  )
),

drop_next as (
  select a.session_key, a.driver_number, a.run, a.starts_run, a.linear, a.prev_pass, min(b.linear) as next_wrap
  from drop_runs as a
  left join drop_runs as b
    on b.session_key = a.session_key
    and b.driver_number = a.driver_number
    and b.run = a.run
    and b.linear >= timestamp_add(a.linear, interval {{ min_lap_us }} microsecond)
  group by a.session_key, a.driver_number, a.run, a.starts_run, a.linear, a.prev_pass
),

wraps as (
  select session_key, driver_number, run, linear, prev_pass, next_wrap
  from drop_next
  where starts_run
  union all
  select n.session_key, n.driver_number, n.run, n.linear, n.prev_pass, n.next_wrap
  from wraps as w
  inner join drop_next as n
    on n.session_key = w.session_key
    and n.driver_number = w.driver_number
    and n.run = w.run
    and n.linear = w.next_wrap
),

-- Each driver's s = 0 passes and last pass, to end a last lap that has no lap_duration,
-- and their wraps, to end any lap that runs on round again.
driver_passes as (
  select
    session_key,
    driver_number,
    array_agg(if(at_m = 0, linear, null) ignore nulls order by linear) as line_passes,
    timestamp_add(max(linear), interval 1 microsecond) as after_last
  from crossings
  group by session_key, driver_number
),

driver_wraps as (
  select
    session_key,
    driver_number,
    array_agg(struct(linear, prev_pass) order by linear) as wrap_passes
  from wraps
  group by session_key, driver_number
),

-- A lap starts at its own s = 0 pass (by date_start, else where the lap before ended), else at its date_start. It ends where the next lap
-- (by number) starts; failing that, after its lap_duration; failing that (a last lap),
-- at the driver's next s = 0 pass or after their last pass. No date_start: no start, no passes.
-- And never past its first wrap after a pass of its own: a lap goes round once, whatever
-- a late date_start, a missed line pass or a fallback says.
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

lap_ends_unwrapped as (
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

-- The first wrap whose previous pass is in the lap already: an out-lap's first pass is a
-- wrap too (pit exit is past the line), but its previous pass belongs to the lap before.
-- A date_start more than line_match_us early (rare) ends its lap at its own line pass.
lap_ends as (
  select
    e.session_key,
    e.driver_number,
    e.lap_number,
    e.lap_start,
    coalesce(
      least(e.lap_end, (select min(p.linear) from unnest(dw.wrap_passes) as p where p.prev_pass >= e.lap_start)),
      e.lap_end
    ) as lap_end
  from lap_ends_unwrapped as e
  left join driver_wraps as dw on dw.session_key = e.session_key and dw.driver_number = e.driver_number
),

-- Passes of other boundaries go to the lap whose span holds them. An s = 0 pass belongs only
-- to the lap it starts (lap_lines), so no lap gets two and none is counted twice.
other_laps as (
  select c.session_key, c.driver_number, c.segment, c.linear, e.lap_number
  from crossings as c
  inner join lap_ends as e
    on e.session_key = c.session_key
    and e.driver_number = c.driver_number
    and c.linear >= e.lap_start
    and c.linear < e.lap_end
  where c.at_m != 0
  -- Spans only overlap when a lap_duration overruns the next start; take the later lap.
  qualify row_number() over (
    partition by c.session_key, c.driver_number, c.segment, c.linear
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
  c.segment,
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
  and o.segment = c.segment
  and o.linear = c.linear
