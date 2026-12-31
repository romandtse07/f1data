-- Every change of place in a race or sprint, grid to classification: the feed's (stg_openf1__overtakes)
-- and the ones it misses (inferred_changes), with when, where and what the passed car was doing.
-- Only what is hard to argue with: what a change meant is in position_change_context.
with sessions as (
  select session_key, session_name, date_start
  from {{ ref('stg_openf1__sessions') }}
  where session_type = 'Race'
),

laps as (
  select
    session_key,
    driver_number,
    -- With no lap 2 on record, what follows lap 1 is on a lap we can't tell.
    if(lap_number = 1 and lead(lap_number) over w > 2, null, lap_number) as lap_number,
    -- Lap 1 began before anything else did: OpenF1 gives some no start, and others the restart.
    if(lap_number = 1, timestamp '1970-01-01', date_start) as date_start,
    lead(date_start) over w as next_start,
    last_lap
  from (
    select *, max(lap_number) over (partition by session_key, driver_number) as last_lap
    from {{ ref('stg_openf1__laps') }}
  )
  where lap_number = 1 or date_start is not null
  window w as (partition by session_key, driver_number order by lap_number)
),

-- A car out on lap 1 can have no laps at all, so until the first car starts lap 2 it's lap 1. With no
-- lap 2 on record, that is a usual lap after the start.
second_laps as (
  select
    l.session_key,
    coalesce(
      min(if(l.lap_number = 2, l.date_start, null)),
      timestamp_add(any_value(e.started_at),
        interval cast(approx_quantiles(l.lap_duration, 2)[offset(1)] * 1000 as int64) millisecond)
    ) as lap_2_at
  from {{ ref('stg_openf1__laps') }} as l
  join (select distinct session_key, started_at from {{ ref('race_ends') }}) as e using (session_key)
  group by 1
),

overtakes as (
  select session_key, meeting_key, date, overtaking_driver_number, overtaken_driver_number, position, 'feed' as source,
    is_contradicted
  from {{ ref('stg_openf1__overtakes') }}
  union all
  select session_key, meeting_key, date, passing_driver_number, passed_driver_number, null, source, false
  from {{ ref('inferred_changes') }}
),

-- A car can't pass one it is already ahead of: the feed sometimes loses a car down the order without
-- a word, then sends it passing everyone again (Lawson, Japan 2026).
sequenced as (
  select
    o.*,
    o.is_contradicted or coalesce(
      lag(o.overtaking_driver_number) over (
        partition by o.session_key, o.is_contradicted, least(o.overtaking_driver_number, o.overtaken_driver_number),
          greatest(o.overtaking_driver_number, o.overtaken_driver_number)
        order by o.date, o.source
      ) = o.overtaking_driver_number,
      gp.grid_position < gq.grid_position,
      false
    ) as is_repeat,
    gp.finished_at as passing_finished_at,
    gq.finished_at as passed_finished_at,
    gp.last_lap = gq.last_lap as same_laps
  from overtakes as o
  left join {{ ref('race_ends') }} as gp
    on gp.session_key = o.session_key and gp.driver_number = o.overtaking_driver_number
  left join {{ ref('race_ends') }} as gq
    on gq.session_key = o.session_key and gq.driver_number = o.overtaken_driver_number
),

-- When each car last won a place: until then it hadn't stopped.
last_gains as (
  select session_key, overtaking_driver_number as driver_number, max(date) as last_gain_at
  from sequenced
  where not is_repeat
  group by 1, 2
),

changes as (
  select
    o.session_key,
    o.meeting_key,
    s.session_name,
    o.date as changed_at,
    o.overtaking_driver_number as passing_driver_number,
    o.overtaken_driver_number as passed_driver_number,
    o.position,
    o.source,
    lp.lap_number as passing_lap,
    lq.lap_number as passed_lap,
    -- A car that stops near the end can be classified, laps down.
    lq.lap_number = lq.last_lap and (coalesce(r.dnf, false)
      or coalesce(not o.same_laps and o.date >= o.passed_finished_at, false))
      -- Out on lap 1 with no laps on record.
      or coalesce(r.dnf, false) and lq.session_key is null and gq.last_lap is null as passed_retiring,
    coalesce(o.date <= g.last_gain_at, false) as passed_gains_later,
    -- The feed adds a time penalty as the cars behind finish, and sends the places lost as
    -- overtakes: the passed car had taken the flag, and first.
    coalesce(not r.dnf and o.same_laps and o.date >= o.passed_finished_at and o.passing_finished_at > o.passed_finished_at, false)
      as passed_after_finish,
    coalesce(o.date < l2.lap_2_at, false) or lp.lap_number = 1 or lq.lap_number = 1 as is_lap_1
  from sequenced as o
  join sessions as s using (session_key)
  left join laps as lp
    on lp.session_key = o.session_key and lp.driver_number = o.overtaking_driver_number
    and o.date >= lp.date_start and (o.date < lp.next_start or lp.next_start is null)
  left join laps as lq
    on lq.session_key = o.session_key and lq.driver_number = o.overtaken_driver_number
    and o.date >= lq.date_start and (o.date < lq.next_start or lq.next_start is null)
  left join {{ ref('stg_openf1__session_result') }} as r
    on r.session_key = o.session_key and r.driver_number = o.overtaken_driver_number
  left join {{ ref('race_ends') }} as gq
    on gq.session_key = o.session_key and gq.driver_number = o.overtaken_driver_number
  left join last_gains as g
    on g.session_key = o.session_key and g.driver_number = o.overtaken_driver_number
  left join second_laps as l2 on l2.session_key = o.session_key
  where not o.is_repeat
),

-- Whether the field was neutralised, or had just been let go. A red-flag restart has a lap to the
-- grid or behind the safety car first.
neutral as (
  select
    c.session_key,
    c.changed_at,
    logical_or(n.started_at <= c.changed_at and (n.ended_at is null or c.changed_at < n.ended_at)) as is_neutralised,
    logical_or(c.changed_at between n.ended_at and timestamp_add(n.ended_at, interval
      if(n.neutralisation_type = 'red_flag', {{ var('red_restart_window_s') }}, {{ var('restart_window_s') }}) second))
      as is_restart
  from (select distinct session_key, changed_at from changes) as c
  join {{ ref('neutralisations') }} as n using (session_key)
  group by 1, 2
),

-- The passed car's visit to the pit lane it was on its way into, in, or just out of.
pitting as (
  select
    c.session_key,
    c.changed_at,
    c.passing_driver_number,
    c.passed_driver_number,
    logical_or(v.is_penalty) as is_penalty,
    logical_or(c.changed_at <= v.lane_out) as in_lane
  from changes as c
  join {{ ref('pit_visits') }} as v
    on v.session_key = c.session_key
    and v.driver_number = c.passed_driver_number
    and c.changed_at between v.loses_from and v.loses_until
  group by 1, 2, 3, 4
),

-- The passing car in the pit lane itself. Where the timing line crosses the lane, the feed puts a car
-- driving in ahead of those still short of the line on track, or stopped on the grid (Bahrain 2026).
from_lane as (
  select distinct c.session_key, c.changed_at, c.passing_driver_number, c.passed_driver_number
  from changes as c
  join {{ ref('pit_visits') }} as v
    on v.session_key = c.session_key
    and v.driver_number = c.passing_driver_number
    and c.changed_at between v.lane_in and v.lane_out
),

-- Where on track: the crossings' swap nearest in time, if they saw one.
swapped as (
  select
    j.session_key,
    j.changed_at,
    j.passing_driver_number,
    j.passed_driver_number,
    w.segment,
    w.segments_spanned
  from changes as j
  join {{ ref('crossing_swaps') }} as w
    on w.session_key = j.session_key
    and w.passing_driver_number = j.passing_driver_number
    and w.passed_driver_number = j.passed_driver_number
    and j.changed_at between timestamp_sub(w.before_at, interval 15 second) and timestamp_add(w.after_at, interval 30 second)
    and w.segments_spanned <= {{ var('pass_max_range') }}
  qualify row_number() over (
    partition by j.session_key, j.changed_at, j.passing_driver_number, j.passed_driver_number
    order by abs(timestamp_diff(j.changed_at, w.after_at, millisecond))
  ) = 1
),

-- Failing that, where the passer was when the feed sent it, less its usual lag. Only between two
-- boundaries in a row.
boundaries as (
  select
    session_key,
    driver_number,
    segment,
    crossed_at,
    lead(crossed_at) over w as next_at,
    lead(segment) over w as next_segment,
    max(segment) over (partition by session_key) as segments
  from (
    select c.session_key, c.driver_number, c.lap_number, c.segment, max(coalesce(c.speed_fit, c.linear)) as crossed_at
    from {{ ref('track_crossings') }} as c
    join sessions as s using (session_key)
    join {{ ref('session_quality') }} as q using (session_key)
    where q.grade != 'unusable' and c.lap_number is not null
    group by 1, 2, 3, 4
  )
  where crossed_at is not null
  window w as (partition by session_key, driver_number order by crossed_at)
),

timed as (
  select
    j.session_key,
    j.changed_at,
    j.passing_driver_number,
    j.passed_driver_number,
    any_value(b.segment) as segment
  from changes as j
  join boundaries as b
    on b.session_key = j.session_key
    and b.driver_number = j.passing_driver_number
    and timestamp_sub(j.changed_at, interval {{ var('feed_lag_s') }} second) >= b.crossed_at
    and timestamp_sub(j.changed_at, interval {{ var('feed_lag_s') }} second) < b.next_at
    and b.next_segment = mod(b.segment, b.segments) + 1
  where j.source = 'feed'
  group by 1, 2, 3, 4
),

located as (
  select
    session_key,
    changed_at,
    passing_driver_number,
    passed_driver_number,
    coalesce(w.segment, t.segment) as segment,
    w.segments_spanned,
    case
      when w.segments_spanned <= {{ var('pass_max_segments') }} then 'crossings'
      when w.segment is not null then 'crossings_wide'
      else 'feed_time'
    end as located_by
  from swapped as w
  full join timed as t using (session_key, changed_at, passing_driver_number, passed_driver_number)
),

sorted as (
  select
    c.*,
    -- The first that fits.
    case
      when c.source = 'disqualification' then 'disqualified'
      when c.source = 'finish_times' then 'penalty_at_finish'
      -- Many places change hands on lap 1, so a car still winning some there was racing.
      when c.passed_retiring and not (c.is_lap_1 and c.passed_gains_later) then 'retirement'
      when p.is_penalty then 'penalty_served'
      when p.in_lane then 'in_pit_lane'
      when p.session_key is not null then 'leaving_pits'
      when f.session_key is not null then 'from_pit_lane'
      when c.is_lap_1 then if(n.is_neutralised, 'under_neutralisation', 'lap_1')
      when c.passing_lap is null or c.passed_lap is null then 'unplaced'
      when c.passed_after_finish then 'penalty_at_finish'
      when n.is_neutralised then 'under_neutralisation'
      when n.is_restart then 'restart'
      else 'racing'
    end as sub_reason
  from changes as c
  left join pitting as p using (session_key, changed_at, passing_driver_number, passed_driver_number)
  left join from_lane as f using (session_key, changed_at, passing_driver_number, passed_driver_number)
  left join neutral as n using (session_key, changed_at)
)

select
  format('%d-%d-%d-%d', s.session_key, unix_millis(s.changed_at), s.passing_driver_number, s.passed_driver_number)
    as change_id,
  s.session_key,
  s.meeting_key,
  s.session_name,
  s.changed_at,
  s.passing_driver_number,
  s.passed_driver_number,
  s.passing_lap,
  s.passed_lap,
  r.reason,
  s.sub_reason,
  s.source,
  s.position,
  lo.segment as pass_segment,
  lo.segments_spanned as pass_segments_spanned,
  lo.located_by as pass_located_by,
  sg.kind as pass_segment_kind,
  sg.label as pass_segment_label
from sorted as s
left join {{ ref('racecraft_codes') }} as r on r.field = 'sub_reason' and r.code = s.sub_reason
left join located as lo using (session_key, changed_at, passing_driver_number, passed_driver_number)
left join {{ source('track', 'segments') }} as sg
  on sg.meeting_key = s.meeting_key and sg.segment = lo.segment and sg.method = '{{ var('centerline_method') }}'
