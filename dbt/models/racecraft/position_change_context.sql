-- What each change of place meant, as far as we can judge: how a stop played out once both cars had
-- made theirs, whether a pass was like for like, and an incident the stewards ruled on. One row per
-- position_changes row, by change_id. Cut-offs and definitions of ours, unlike the facts there.
with -- Each lap's pace against the field's on the same lap, so rain and fuel cancel. Laps in or out of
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

changes as (
  select * from {{ ref('position_changes') }}
),

neutral as (
  select distinct c.change_id
  from changes as c
  join {{ ref('neutralisations') }} as n
    on n.session_key = c.session_key
    and n.started_at <= c.changed_at
    and (n.ended_at is null or c.changed_at < n.ended_at)
),

-- The stops either car had made (the one the passed car is in counts), and the passer's next stop.
with_stops as (
  select
    c.change_id,
    countif(st.driver_number = c.passing_driver_number and not st.is_penalty and st.lane_out <= c.changed_at)
      as passing_stops,
    countif(st.driver_number = c.passed_driver_number and not st.is_penalty and st.loses_from <= c.changed_at)
      as passed_stops,
    coalesce(logical_or(st.driver_number = c.passed_driver_number and st.holds_time_penalty
      and c.changed_at between st.loses_from and st.loses_until), false) as passed_holding_time_penalty,
    min_by(struct(st.loses_from, st.lane_out, st.loses_until),
      if(st.driver_number = c.passing_driver_number and not st.is_penalty and st.lane_out > c.changed_at,
        st.lane_out, null)) as next_stop,
    min_by(struct(st.lane_in, st.made_under, st.in_lap),
      if(st.driver_number = c.passing_driver_number and not st.is_penalty and st.lane_out > c.changed_at,
        st.lane_out, null)) as passing_next,
    max_by(struct(st.lane_in, st.made_under, st.in_lap),
      if(st.driver_number = c.passing_driver_number and not st.is_penalty and st.lane_out <= c.changed_at,
        st.lane_out, null)) as passing_last,
    max_by(struct(st.lane_in, st.made_under, st.in_lap),
      if(st.driver_number = c.passing_driver_number and not st.is_penalty
        and c.changed_at between st.lane_in and st.lane_out, st.lane_out, null)) as passing_now,
    max_by(struct(st.lane_in, st.made_under, st.in_lap),
      if(st.driver_number = c.passed_driver_number and not st.is_penalty
        and c.changed_at between st.loses_from and st.loses_until, st.lane_out, null)) as passed_stop
  from changes as c
  left join {{ ref('pit_visits') }} as st
    on st.session_key = c.session_key
    and st.driver_number in (c.passing_driver_number, c.passed_driver_number)
  group by 1
),

-- Places won in the pit lane and lost again within the visit: the timing line's doing.
blips as (
  select distinct c.change_id
  from changes as c
  join {{ ref('pit_visits') }} as v
    on v.session_key = c.session_key
    and v.driver_number = c.passing_driver_number
    and c.changed_at between v.lane_in and v.lane_out
  join changes as b
    on b.session_key = c.session_key
    and b.passing_driver_number = c.passed_driver_number
    and b.passed_driver_number = c.passing_driver_number
    and b.changed_at > c.changed_at
    and b.changed_at <= v.loses_until
  where c.sub_reason = 'from_pit_lane'
),

-- The first time the passed car took the place back, blips aside.
swapped_back as (
  select c.change_id, min_by(b.change_id, b.changed_at) as regained_id, min(b.changed_at) as regained_at
  from changes as c
  join changes as b
    on b.session_key = c.session_key
    and b.passing_driver_number = c.passed_driver_number
    and b.passed_driver_number = c.passing_driver_number
    and b.changed_at > c.changed_at
  where b.change_id not in (select change_id from blips)
  group by 1
),

joined as (
  select
    c.*,
    w.* except (change_id, passing_next, passing_last, passing_now, passed_stop),
    -- The two stops a place changed over: the one the passed car was in, and the passer's that
    -- answers it: the one it was in too, else its last if it had stopped as often, else its next.
    if(c.reason = 'pit_stop', w.passed_stop, null) as passed_stop,
    if(c.reason = 'pit_stop' and c.sub_reason != 'from_pit_lane',
      coalesce(w.passing_now, if(w.passing_stops >= w.passed_stops, w.passing_last, w.passing_next)), null) as passing_stop,
    b.regained_id,
    b.regained_at,
    -- A pit cycle: the place came with one stop and went back with the other car's next one.
    coalesce(c.reason = 'pit_stop'
      and b.regained_at between w.next_stop.loses_from and w.next_stop.loses_until, false) as opens_cycle
  from changes as c
  join with_stops as w using (change_id)
  left join swapped_back as b using (change_id)
),

-- How many cars the passer went by at that same instant. After lap 1 nobody passes many: it is the feed,
-- or a car we don't know was in the pit lane.
at_once as (
  select change_id, count(*) over (partition by session_key, changed_at, passing_driver_number) as passed_at_once
  from changes
  where reason = 'on_track' and sub_reason != 'lap_1' and source = 'feed'
),

-- A gap sample from just before the change; none is as recent for the leader or a lapped car.
gaps as (
  select
    c.change_id,
    array_agg(i.interval_s ignore nulls order by i.date desc limit 1)[safe_offset(0)] as gap_before_s
  from changes as c
  join {{ ref('stg_openf1__intervals') }} as i
    on i.session_key = c.session_key
    and i.driver_number = c.passing_driver_number
    and i.date between timestamp_sub(c.changed_at, interval {{ var('gap_before_window_s') }} second)
      and timestamp_sub(c.changed_at, interval 1 second)
  group by 1
),

-- The last incident between cars the passed car was in shortly before (incident_at is to the minute).
-- Once it has lost a place and taken it back since, losing it again is down to racing; a swap inside
-- the incident's minute may have come before it. What the stewards took at the finish isn't its doing.
incidents as (
  select
    j.change_id,
    max_by(f.fault, f.incident_at) as fault,
    max(f.incident_at) as incident_at
  from joined as j
  join {{ ref('incident_fault') }} as f
    on f.session_key = j.session_key
    and f.driver_number = j.passed_driver_number
    and j.changed_at between f.incident_at
      and timestamp_add(f.incident_at, interval 60 + {{ var('incident_window_s') }} second)
  where j.sub_reason not in ('penalty_at_finish', 'disqualified')
    and not exists (
      select 1 from joined as b
      where b.session_key = j.session_key
        and b.passing_driver_number = j.passing_driver_number
        and b.passed_driver_number = j.passed_driver_number
        and b.changed_at >= timestamp_add(f.incident_at, interval 60 second)
        and b.regained_at < j.changed_at
    )
  group by 1
)

select
  j.change_id,
  j.session_key,
  j.changed_at,
  j.passing_driver_number,
  j.passed_driver_number,
  case
    when j.reason = 'pit_stop' then
      case
        when j.opens_cycle or cl.regained_id is not null then 'pit_cycle'
        -- Gained in the pit lane and kept: neither car's strategy says anything about it.
        when j.sub_reason = 'from_pit_lane' then null
        when j.passing_stops >= j.passed_stops then 'pit_undercut'
        when j.next_stop.lane_out is not null
          and (j.regained_at is null or j.regained_at > j.next_stop.lane_out) then 'pit_overcut'
        else 'pit_offset'
      end
    -- On lap 1 the field is bunched up: not a pass like the others.
    when j.reason = 'on_track' and j.sub_reason != 'lap_1' then
      case
        when op.pace_vs_own > {{ var('slow_car_ratio') }} then 'on_track_slow_car'
        when j.passing_stops = j.passed_stops then 'on_track_level'
        else 'on_track_offset'
      end
  end as context,
  i.fault as passed_incident_fault,
  i.incident_at as passed_incident_at,
  n.change_id is not null as is_neutralised,
  j.passed_holding_time_penalty,
  op.pace_vs_own as passed_pace_vs_own,
  j.passing_stops,
  j.passed_stops,
  j.passing_stop.made_under as passing_stop_under,
  j.passed_stop.made_under as passed_stop_under,
  j.passing_stop.lane_in as passing_stop_at,
  j.passed_stop.lane_in as passed_stop_at,
  j.passing_stop.in_lap - j.passed_stop.in_lap as stop_laps_apart,
  sp.compound as passing_compound,
  sq.compound as passed_compound,
  sp.tyre_age as passing_tyre_age,
  sq.tyre_age as passed_tyre_age,
  g.gap_before_s,
  j.regained_at,
  o.passed_at_once,
  coalesce(o.passed_at_once >= {{ var('places_won_at_once') }}, false) as is_doubtful
from joined as j
left join (select distinct regained_id from joined where opens_cycle) as cl on cl.regained_id = j.change_id
left join neutral as n on n.change_id = j.change_id
left join gaps as g on g.change_id = j.change_id
left join at_once as o on o.change_id = j.change_id
left join incidents as i on i.change_id = j.change_id
left join own_pace as op
  on op.session_key = j.session_key and op.driver_number = j.passed_driver_number and op.lap_number = j.passed_lap
left join {{ ref('stint_laps') }} as sp
  on sp.session_key = j.session_key and sp.driver_number = j.passing_driver_number and sp.lap_number = j.passing_lap
left join {{ ref('stint_laps') }} as sq
  on sq.session_key = j.session_key and sq.driver_number = j.passed_driver_number and sq.lap_number = j.passed_lap
