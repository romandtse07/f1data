-- Every change of place in a race or sprint, grid to classification (stg_openf1__overtakes, and
-- inferred_changes for the ones it misses), with what caused it: change_type, described in the racecraft_codes seed. The feed counts them all alike, and most
-- aren't passes on track.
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

-- Each lap's pace against the field's on the same lap, so rain and fuel cancel. Laps in or out of
-- the pits, lap 1 and neutralised ones say nothing about the car.
lap_pace as (
  select
    l.session_key,
    l.driver_number,
    l.lap_number,
    l.lap_duration / n.field_median_s as pace
  from {{ ref('stg_openf1__laps') }} as l
  join {{ ref('neutralised_laps') }} as n using (session_key, lap_number)
  where l.lap_number > 1
    and l.lap_duration is not null
    and not coalesce(l.is_pit_out_lap, false)
    and not exists (
      select 1 from {{ ref('pit_visits') }} as v
      where v.session_key = l.session_key
        and v.driver_number = l.driver_number
        -- lane_out falls just after the in-lap ends, in the out-lap.
        and v.lane_in <= timestamp_add(l.date_start, interval cast(l.lap_duration * 1000 as int64) millisecond)
        and v.lane_out >= l.date_start
    )
    and not exists (
      select 1 from {{ ref('neutralisations') }} as z
      where z.session_key = l.session_key
        and z.started_at <= timestamp_add(l.date_start, interval cast(l.lap_duration * 1000 as int64) millisecond)
        and (z.ended_at is null or z.ended_at >= l.date_start)
    )
),

-- Against the car's own median over its laps just before: over 1, slower than it had been.
-- Null with too few to go by.
own_pace as (
  select
    a.session_key,
    a.driver_number,
    a.lap_number,
    if(count(b.pace) >= {{ var('slow_car_min_laps') }},
      any_value(a.pace) / approx_quantiles(b.pace, 2)[offset(1)], null) as pace_vs_own
  from lap_pace as a
  left join lap_pace as b
    on b.session_key = a.session_key
    and b.driver_number = a.driver_number
    and b.lap_number between a.lap_number - {{ var('slow_car_window_laps') }} and a.lap_number - 1
  group by 1, 2, 3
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
    o.is_repeat,
    lp.lap_number as passing_lap,
    lq.lap_number as passed_lap,
    -- A car that stops near the end can be classified, laps down.
    lq.lap_number = lq.last_lap and (coalesce(r.dnf, false)
      or coalesce(not o.same_laps and o.date >= o.passed_finished_at, false)) as passed_retiring,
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
  left join second_laps as l2 on l2.session_key = o.session_key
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

-- The stops either car had made (the one the passed car is in counts), whether the passed car is
-- in the lane, and the passer's next stop.
with_stops as (
  select
    c.session_key,
    c.changed_at,
    c.passing_driver_number,
    c.passed_driver_number,
    countif(st.driver_number = c.passing_driver_number and not st.is_penalty and st.lane_out <= c.changed_at)
      as passing_stops,
    countif(st.driver_number = c.passed_driver_number and not st.is_penalty and st.loses_from <= c.changed_at)
      as passed_stops,
    logical_or(st.driver_number = c.passed_driver_number and not st.is_penalty and c.changed_at between st.loses_from and st.loses_until)
      as passed_in_lane,
    logical_or(st.driver_number = c.passed_driver_number and st.is_penalty and c.changed_at between st.loses_from and st.loses_until)
      as passed_serving_penalty,
    logical_or(st.driver_number = c.passed_driver_number and st.holds_time_penalty and c.changed_at between st.loses_from and st.loses_until)
      as passed_holding_time_penalty,
    min(if(st.driver_number = c.passing_driver_number and not st.is_penalty and st.lane_out > c.changed_at,
      st.lane_out, null)) as next_stop_out,
    min(if(st.driver_number = c.passing_driver_number and not st.is_penalty and st.lane_out > c.changed_at,
      st.loses_from, null)) as next_stop_from,
    min(if(st.driver_number = c.passing_driver_number and not st.is_penalty and st.lane_out > c.changed_at,
      st.loses_until, null)) as next_stop_until
  from changes as c
  left join {{ ref('pit_visits') }} as st
    on st.session_key = c.session_key
    and st.driver_number in (c.passing_driver_number, c.passed_driver_number)
  group by 1, 2, 3, 4
),

-- The first time the passed car took the place back.
swapped_back as (
  select
    c.session_key,
    c.changed_at,
    c.passing_driver_number,
    c.passed_driver_number,
    min(b.changed_at) as regained_at
  from changes as c
  join changes as b
    on b.session_key = c.session_key
    and b.passing_driver_number = c.passed_driver_number
    and b.passed_driver_number = c.passing_driver_number
    and b.changed_at > c.changed_at
    and not b.is_repeat
  where not c.is_repeat
  group by 1, 2, 3, 4
),

joined as (
  select
    c.*,
    coalesce(n.is_neutralised, false) as is_neutralised,
    coalesce(n.is_restart, false) as is_restart,
    w.* except (session_key, changed_at, passing_driver_number, passed_driver_number),
    b.regained_at,
    -- A pit cycle: the place came with one stop and went back with the other car's next one.
    coalesce(w.passed_in_lane and b.regained_at between w.next_stop_from and w.next_stop_until, false) as opens_cycle
  from changes as c
  join with_stops as w using (session_key, changed_at, passing_driver_number, passed_driver_number)
  left join neutral as n using (session_key, changed_at)
  left join swapped_back as b using (session_key, changed_at, passing_driver_number, passed_driver_number)
),

closers as (
  select distinct
    session_key,
    regained_at as changed_at,
    passed_driver_number as passing_driver_number,
    passing_driver_number as passed_driver_number
  from joined
  where opens_cycle
),

-- A gap sample from just before the change; none is as recent for the leader or a lapped car.
gaps as (
  select
    j.session_key,
    j.changed_at,
    j.passing_driver_number,
    j.passed_driver_number,
    array_agg(i.interval_s ignore nulls order by i.date desc limit 1)[safe_offset(0)] as gap_before_s
  from joined as j
  join {{ ref('stg_openf1__intervals') }} as i
    on i.session_key = j.session_key
    and i.driver_number = j.passing_driver_number
    and i.date between timestamp_sub(j.changed_at, interval {{ var('gap_before_window_s') }} second)
      and timestamp_sub(j.changed_at, interval 1 second)
  group by 1, 2, 3, 4
),

-- The last incident between cars the passed car was in shortly before (incident_at is to the minute).
-- Once it has lost a place and taken it back since, losing it again is down to racing; a swap inside
-- the incident's minute may have come before it.
incidents as (
  select
    j.session_key,
    j.changed_at,
    j.passing_driver_number,
    j.passed_driver_number,
    array_agg(f.fault order by f.incident_at desc limit 1)[offset(0)] as fault
  from joined as j
  join {{ ref('incident_fault') }} as f
    on f.session_key = j.session_key
    and f.driver_number = j.passed_driver_number
    and j.changed_at between f.incident_at
      and timestamp_add(f.incident_at, interval 60 + {{ var('incident_window_s') }} second)
  where not exists (
    select 1 from swapped_back as b
    where b.session_key = j.session_key
      and b.passing_driver_number = j.passing_driver_number
      and b.passed_driver_number = j.passed_driver_number
      and b.changed_at >= timestamp_add(f.incident_at, interval 60 second)
      and b.regained_at < j.changed_at
  )
  group by 1, 2, 3, 4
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
  from joined as j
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
  from joined as j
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

typed as (
  select
    j.session_key,
    j.meeting_key,
    j.session_name,
    j.changed_at,
    j.passing_driver_number,
    j.passed_driver_number,
    j.position,
    j.source,
    j.passing_lap,
    j.passed_lap,
    case
      when j.is_repeat then 'feed_repeat'
      when j.source = 'disqualification' then 'disqualified'
      when j.source = 'finish_times' then 'penalty_at_finish'
      when j.is_lap_1 then 'lap_1'
      when j.passing_lap is null or j.passed_lap is null then 'unplaced'
      when j.passed_retiring then 'retirement'
      when j.passed_serving_penalty then 'penalty_served'
      when j.opens_cycle or c.session_key is not null then 'pit_cycle'
      when j.passed_in_lane and j.passing_stops >= j.passed_stops then 'pit_undercut'
      when j.passed_in_lane and j.next_stop_out is not null
        and (j.regained_at is null or j.regained_at > j.next_stop_out) then 'pit_overcut'
      when j.passed_in_lane then 'pit_offset'
      when j.passed_after_finish then 'penalty_at_finish'
      when j.is_neutralised then 'neutralised'
      when j.is_restart then 'restart'
      when op.pace_vs_own > {{ var('slow_car_ratio') }} then 'on_track_slow_car'
      when j.passing_stops = j.passed_stops then 'on_track'
      else 'on_track_offset'
    end as change_type,
    j.is_neutralised,
    coalesce(j.passed_holding_time_penalty, false) as passed_holding_time_penalty,
    op.pace_vs_own as passed_pace_vs_own,
    j.passing_stops,
    j.passed_stops,
    sp.compound as passing_compound,
    sq.compound as passed_compound,
    sp.tyre_age as passing_tyre_age,
    sq.tyre_age as passed_tyre_age,
    g.gap_before_s,
    j.regained_at,
    i.fault as passed_incident_fault,
    lo.segment as pass_segment,
    lo.segments_spanned as pass_segments_spanned,
    lo.located_by as pass_located_by,
    sg.kind as pass_segment_kind,
    sg.label as pass_segment_label
  from joined as j
  left join closers as c using (session_key, changed_at, passing_driver_number, passed_driver_number)
  left join gaps as g using (session_key, changed_at, passing_driver_number, passed_driver_number)
  left join incidents as i using (session_key, changed_at, passing_driver_number, passed_driver_number)
  left join located as lo using (session_key, changed_at, passing_driver_number, passed_driver_number)
  left join {{ source('track', 'segments') }} as sg
    on sg.meeting_key = j.meeting_key and sg.segment = lo.segment and sg.method = '{{ var('centerline_method') }}'
  left join own_pace as op
    on op.session_key = j.session_key and op.driver_number = j.passed_driver_number and op.lap_number = j.passed_lap
  left join {{ ref('stint_laps') }} as sp
    on sp.session_key = j.session_key and sp.driver_number = j.passing_driver_number and sp.lap_number = j.passing_lap
  left join {{ ref('stint_laps') }} as sq
    on sq.session_key = j.session_key and sq.driver_number = j.passed_driver_number and sq.lap_number = j.passed_lap
)

select
  *,
  -- What the ledger books each side of it to, null for the feed's repeats. An incident takes the
  -- loss, but for one the stewards took after the flag; the car that gains keeps the change's own type.
  if(change_type = 'feed_repeat', null, change_type) as passing_cause,
  case
    when change_type = 'feed_repeat' then null
    when change_type in ('penalty_at_finish', 'disqualified') then change_type
    when passed_incident_fault = 'other' then 'incident_not_at_fault'
    when passed_incident_fault = 'own' then 'incident_at_fault'
    when passed_incident_fault = 'none' then 'incident_no_fault'
    else change_type
  end as passed_cause
from typed
