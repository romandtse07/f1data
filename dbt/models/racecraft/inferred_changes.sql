{{ config(materialized='view') }}
-- Changes of place OpenF1's overtakes miss, by the evidence for them (source). None comes from the
-- running order or the classification, so those can check the result.
--   line_order: two cars start a lap (or finish) in another order than the lap before and the
--     overtakes since say. Lap 1 starts in grid order.
--   laps_completed: one gets to a line the other never does, having stopped or finished laps down.
--   finish_times: penalties added to the finish times, or laps taken away, change the order.
--   disqualification: a disqualified car loses its place to all behind it.
with ends as (
  select e.*, coalesce(p.seconds_added, 0) as seconds_added,
    coalesce(p.laps_deducted, 0) as laps_deducted, e.last_lap - coalesce(p.laps_deducted, 0) as laps_counted, coalesce(r.dnf, false) as dnf, coalesce(r.dsq or p.disqualified, false) as dsq, r.position is not null as is_classified,
    timestamp_add(e.finished_at, interval coalesce(p.seconds_added, 0) second) as settled_at
  from {{ ref('race_ends') }} as e
  left join {{ ref('stg_openf1__session_result') }} as r using (session_key, driver_number)
  left join (
    select session_key, driver_number, sum(seconds_added_to_result) as seconds_added,
      sum(laps_deducted) as laps_deducted,
      logical_or(served_how = 'disqualified') as disqualified
    from {{ ref('penalties') }}
    group by 1, 2
  ) as p using (session_key, driver_number)
),

-- The end of a car's last lap stands as the start of one more.
line as (
  -- A millisecond a place: only the order matters.
  select session_key, meeting_key, driver_number, 1 as lap_number,
    timestamp_add(started_at, interval grid_position millisecond) as crossed_at
  from ends
  union all
  select l.session_key, l.meeting_key, l.driver_number, l.lap_number, l.date_start
  from {{ ref('stg_openf1__laps') }} as l
  join ends as e using (session_key, driver_number)
  where l.lap_number between 2 and e.last_lap and l.date_start is not null
  union all
  select session_key, meeting_key, driver_number, last_lap + 1, finished_at
  from ends
  where finished_at is not null
),

crossings as (
  select l.*, e.last_lap, max(l.lap_number) over (partition by l.session_key, l.driver_number) as last_line
  from line as l
  join ends as e using (session_key, driver_number)
),

orders as (
  select
    a.session_key,
    a.meeting_key,
    a.driver_number as car_a,
    b.driver_number as car_b,
    a.lap_number,
    a.crossed_at < b.crossed_at as a_ahead,
    least(a.crossed_at, b.crossed_at) as first_at,
    greatest(a.crossed_at, b.crossed_at) as both_at,
    false as is_last
  from crossings as a
  join crossings as b
    on b.session_key = a.session_key
    and b.lap_number = a.lap_number
    and b.driver_number > a.driver_number
    -- Closer than lap starts are good for, the order is anyone's guess.
    and (a.lap_number = 1
      or abs(timestamp_diff(a.crossed_at, b.crossed_at, millisecond)) >= {{ var('line_clear_s') }} * 1000)
  union all
  select
    f.session_key,
    f.meeting_key,
    least(f.driver_number, o.driver_number),
    greatest(f.driver_number, o.driver_number),
    o.last_line + 1,
    f.driver_number < o.driver_number,
    f.crossed_at,
    f.crossed_at,
    true
  from crossings as f
  join (select distinct session_key, driver_number, last_lap, last_line from crossings) as o
    on o.session_key = f.session_key
    and f.lap_number > o.last_line
    -- A car with no lap on record has no last_lap; one with no time for its last did finish it.
    and f.last_lap > coalesce(o.last_lap, 0)
  qualify row_number() over (
    partition by f.session_key, f.driver_number, o.driver_number order by f.lap_number
  ) = 1
),

-- An order that holds for one line only is a wrong date_start, not two passes.
steady as (
  select *
  from orders
  where true
  qualify coalesce(a_ahead = lag(a_ahead) over w, true) or coalesce(a_ahead = lead(a_ahead) over w, true)
  window w as (partition by session_key, car_a, car_b order by lap_number)
),

steps as (
  select
    *,
    lag(a_ahead) over w as a_was_ahead,
    lag(first_at) over w as from_at,
    lag(both_at) over w as from_both_at
  from steady
  window w as (partition by session_key, car_a, car_b order by lap_number)
),

-- As the cars behind finish, the feed sends places lost to a time penalty as overtakes: the passed
-- car had taken the flag, and first.
feed as (
  select
    o.session_key,
    least(o.overtaking_driver_number, o.overtaken_driver_number) as car_a,
    greatest(o.overtaking_driver_number, o.overtaken_driver_number) as car_b,
    o.date,
    o.overtaking_driver_number < o.overtaken_driver_number as a_passed,
    coalesce(not q.dnf and p.last_lap = q.last_lap and o.date >= q.finished_at and p.finished_at > q.finished_at, false)
      as is_after_finish
  from {{ ref('stg_openf1__overtakes') }} as o
  left join ends as p on p.session_key = o.session_key and p.driver_number = o.overtaking_driver_number
  left join ends as q on q.session_key = o.session_key and q.driver_number = o.overtaken_driver_number
  where not o.is_contradicted
),

-- What the feed says the order is at this line: its last overtake between the two since the line
-- before, or no change. It can be late with one, and later still with a car that has stopped.
expected as (
  select
    s.session_key,
    s.car_a,
    s.car_b,
    s.lap_number,
    array_agg(if(f.date <= s.both_at, f.a_passed, null) ignore nulls order by f.date desc limit 1)[safe_offset(0)]
      as a_ahead_on_time,
    array_agg(f.a_passed order by f.date desc limit 1)[offset(0)] as a_ahead_late,
    max(if(f.date <= s.both_at, f.date, null)) as last_on_time_at,
    max(f.date) as last_overtake_at
  from steps as s
  join feed as f
    on f.session_key = s.session_key
    and f.car_a = s.car_a
    and f.car_b = s.car_b
    and f.date > s.from_both_at
    and not f.is_after_finish
    and (s.is_last or f.date <= timestamp_add(s.both_at, interval {{ var('feed_late_s') }} second))
  where s.a_was_ahead is not null
  group by 1, 2, 3, 4
),

on_the_road as (
  select
    s.session_key,
    s.meeting_key,
    s.car_a,
    s.car_b,
    s.a_ahead,
    if(s.is_last, 'laps_completed', 'line_order') as source,
    -- After anything the feed says to the contrary.
    coalesce(e.last_on_time_at, s.from_at) as from_at,
    if(e.last_overtake_at >= s.both_at,
      timestamp_add(e.last_overtake_at, interval 1 millisecond), s.both_at) as both_at
  from steps as s
  left join expected as e using (session_key, car_a, car_b, lap_number)
  where s.a_was_ahead is not null
    and (s.is_last or s.a_ahead != coalesce(e.a_ahead_on_time, s.a_was_ahead))
    and s.a_ahead != coalesce(e.a_ahead_late, s.a_was_ahead)
    -- With one just after the line the feed may only be early: the next line tells.
    and (s.is_last or coalesce(e.last_overtake_at <= s.both_at, true))
),

-- Two cars that finished on the same lap (or one had laps taken away), in the order the road and the feed leave them.
finishes as (
  select
    s.session_key,
    s.meeting_key,
    s.car_a,
    s.car_b,
    any_value(ea.settled_at) as a_settled_at,
    any_value(ea.laps_counted) as a_laps,
    any_value(eb.laps_counted) as b_laps,
    any_value(ea.seconds_added != eb.seconds_added or ea.laps_counted != eb.laps_counted) as penalties_differ,
    any_value(eb.settled_at) as b_settled_at,
    coalesce(array_agg(f.a_passed ignore nulls order by f.date desc limit 1)[safe_offset(0)], any_value(s.a_ahead))
      as a_ahead,
    max(f.date) as last_overtake_at
  from (
    select * from steady where true
    qualify row_number() over (partition by session_key, car_a, car_b order by lap_number desc) = 1
  ) as s
  join ends as ea on ea.session_key = s.session_key and ea.driver_number = s.car_a
  join ends as eb on eb.session_key = s.session_key and eb.driver_number = s.car_b
  left join feed as f
    on f.session_key = s.session_key and f.car_a = s.car_a and f.car_b = s.car_b
    and (f.date > s.both_at or f.is_after_finish)
  where (ea.last_lap = eb.last_lap or ea.laps_deducted + eb.laps_deducted > 0)
    and ea.finished_at is not null and eb.finished_at is not null
    and ea.is_classified and eb.is_classified
  group by 1, 2, 3, 4
),

settled as (
  select
    session_key,
    meeting_key,
    car_a,
    car_b,
    a_should_be_ahead as a_ahead,
    'finish_times' as source,
    cast(null as timestamp) as from_at,
    greatest(a_settled_at, b_settled_at, coalesce(timestamp_add(last_overtake_at, interval 1 millisecond), a_settled_at))
      as both_at
  from (select *, if(a_laps = b_laps, a_settled_at < b_settled_at, a_laps > b_laps) as a_should_be_ahead from finishes)
  -- With a penalty between them the feed can't know better, however close.
  where (penalties_differ
      or abs(timestamp_diff(a_settled_at, b_settled_at, millisecond)) >= {{ var('line_clear_s') }} * 1000)
    and a_ahead != a_should_be_ahead
),

-- Decided long after; dated just after the last car is home.
race_over as (
  select session_key, timestamp_add(max(done_at), interval 1 minute) as over_at
  from (
    select session_key, settled_at as done_at from ends
    union all
    select session_key, date from feed
  )
  group by 1
),

-- Behind on the road or with penalties: finish_times leaves out a car that isn't classified. One
-- already ahead comes out as a repeat in position_changes.
disqualified as (
  select
    d.session_key,
    d.meeting_key,
    least(d.driver_number, c.driver_number) as car_a,
    greatest(d.driver_number, c.driver_number) as car_b,
    c.driver_number < d.driver_number as a_ahead,
    'disqualification' as source,
    cast(null as timestamp) as from_at,
    o.over_at as both_at
  from ends as d
  join ends as c
    on c.session_key = d.session_key
    and c.is_classified
    and (c.last_lap < d.last_lap or (c.last_lap = d.last_lap and (c.finished_at > d.finished_at or c.settled_at > d.settled_at)))
  join race_over as o on o.session_key = d.session_key
  where d.dsq
),

changes as (
  select session_key, meeting_key, source, from_at, both_at,
    if(a_ahead, car_a, car_b) as passing_driver_number,
    if(a_ahead, car_b, car_a) as passed_driver_number
  from (
    select * from on_the_road
    union all
    select session_key, meeting_key, car_a, car_b, a_ahead, source, from_at, both_at from settled
    union all
    select session_key, meeting_key, car_a, car_b, a_ahead, source, from_at, both_at from disqualified
  )
),

located as (
  select c.*, s.after_at
  from changes as c
  left join {{ ref('crossing_swaps') }} as s
    on s.session_key = c.session_key
    and s.passing_driver_number = c.passing_driver_number
    and s.passed_driver_number = c.passed_driver_number
    and c.source = 'line_order'
    and s.after_at between c.from_at and timestamp_add(c.both_at, interval 5 second)
  qualify row_number() over (
    partition by c.session_key, c.passing_driver_number, c.passed_driver_number, c.both_at
    order by s.after_at desc
  ) = 1
)

select
  session_key,
  meeting_key,
  -- When they swapped on track where crossing_swaps saw it, else when both had crossed the line. One
  -- swap places one pass: a later one it also fits goes by the line.
  if(
    row_number() over (
      partition by session_key, passing_driver_number, passed_driver_number, after_at order by both_at
    ) = 1,
    coalesce(after_at, both_at),
    both_at
  ) as date,
  passing_driver_number,
  passed_driver_number,
  source
from located
