-- Every pit lane visit: OpenF1's own rows, and for races and sprints the ones it is missing (all of
-- them before Spain 2023), from the out-lap each leaves in the laps. For those the times are
-- estimates: how long after the out-lap's start a car leaves the lane, and how long it is in it,
-- as is usual at the circuit. A car that came in to retire has no out-lap, so stays missing.
-- Outside races OpenF1 gives a visit the lap the car went out on, so the in-lap is the one before.
-- After a red flag its duration there can run from the visit before, laps driven since included.
with lap_starts as (
  select session_key, driver_number, lap_number, date_start
  from {{ ref('stg_openf1__laps') }}
),

real as (
  select
    p.session_key,
    p.meeting_key,
    p.driver_number,
    -- None for a car that began the session in the garage.
    if(s.session_type = 'Race', p.lap_number, nullif(p.lap_number - 1, 0)) as lap_number,
    p.date,
    if(
      s.session_type != 'Race'
        and timestamp_sub(p.date, interval cast(p.lane_duration * 1000 as int64) millisecond) < i.date_start,
      null, p.lane_duration) as lane_duration,
    p.stop_duration,
    m.circuit_key,
    s.session_type
  from {{ ref('stg_openf1__pit') }} as p
  left join {{ ref('stg_openf1__sessions') }} as s using (session_key)
  left join {{ ref('stg_openf1__meetings') }} as m on m.meeting_key = p.meeting_key
  left join lap_starts as i
    on i.session_key = p.session_key
    and i.driver_number = p.driver_number
    and i.lap_number = p.lap_number - 1
),

laps as (
  select
    l.session_key,
    l.meeting_key,
    l.driver_number,
    l.lap_number,
    l.date_start,
    coalesce(l.is_pit_out_lap, false) and l.lap_number > 1 as is_out_lap,
    lag(l.date_start) over w as in_lap_start,
    percentile_cont(l.lap_duration, 0.5) over (partition by l.session_key) as usual_lap_s,
    m.circuit_key
  from {{ ref('stg_openf1__laps') }} as l
  join {{ ref('stg_openf1__sessions') }} as s using (session_key)
  left join {{ ref('stg_openf1__meetings') }} as m on m.meeting_key = l.meeting_key
  where s.session_type = 'Race'
  window w as (partition by l.session_key, l.driver_number order by l.lap_number)
),

-- An out-lap starts at the line while the car is in the lane, or about then: a stop on record then
-- is its own. By time, as the stop's lap_number can be wrong.
out_laps as (
  select
    l.session_key,
    l.meeting_key,
    l.driver_number,
    l.lap_number,
    l.date_start,
    l.in_lap_start,
    l.usual_lap_s,
    l.circuit_key,
    max(p.date) as left_at,
    max_by(p.lane_duration, p.date) as lane_duration
  from laps as l
  left join real as p
    on p.session_key = l.session_key
    and p.driver_number = l.driver_number
    and l.date_start between
      timestamp_sub(p.date, interval cast((coalesce(p.lane_duration, {{ var('pit_lane_default_s') }}) + {{ var('pit_match_slack_s') }}) * 1000 as int64) millisecond)
      and timestamp_add(p.date, interval {{ var('pit_match_slack_s') }} second)
  where l.is_out_lap and l.date_start is not null
  group by 1, 2, 3, 4, 5, 6, 7, 8
),

-- Stops under a red flag last as long as it does, so only ordinary ones.
usual as (
  select
    circuit_key,
    approx_quantiles(timestamp_diff(left_at, date_start, millisecond), 2)[offset(1)] as exit_after_ms,
    approx_quantiles(lane_duration, 2)[offset(1)] as lane_duration
  from out_laps
  where lane_duration < {{ var('pit_usual_max_s') }} and circuit_key is not null
  -- And over all of them (null), for a circuit with none of its own.
  group by rollup (circuit_key)
),

estimated as (
  select
    o.*,
    coalesce(u.lane_duration, every.lane_duration) as usual_lane_s,
    timestamp_add(o.date_start, interval coalesce(u.exit_after_ms, every.exit_after_ms) millisecond) as lane_out
  from (select * except (lane_duration) from out_laps where left_at is null) as o
  left join usual as u on u.circuit_key = o.circuit_key
  join usual as every on every.circuit_key is null
),

-- A car in the lane under a red flag stays until the restart. Where its out-lap only began then, it
-- came in about when it would have ended its lap, and not before the flag.
missing as (
  select
    e.session_key,
    e.meeting_key,
    e.driver_number,
    e.lap_number - 1 as lap_number,
    greatest(e.lane_out, coalesce(max(n.ended_at), e.lane_out)) as date,
    if(
      max(n.ended_at) is null,
      e.usual_lane_s,
      timestamp_diff(
        greatest(e.lane_out, max(n.ended_at)),
        if(
          e.date_start < max(n.ended_at),
          timestamp_sub(e.lane_out, interval cast(e.usual_lane_s * 1000 as int64) millisecond),
          greatest(max(n.started_at), timestamp_add(coalesce(e.in_lap_start, max(n.started_at)), interval cast(e.usual_lap_s * 1000 as int64) millisecond))
        ),
        millisecond
      ) / 1000
    ) as lane_duration
  from estimated as e
  left join {{ ref('neutralisations') }} as n
    on n.session_key = e.session_key
    and n.neutralisation_type = 'red_flag'
    and e.in_lap_start < n.ended_at
    and e.lane_out > n.started_at
  group by e.session_key, e.meeting_key, e.driver_number, e.lap_number, e.lane_out, e.usual_lane_s,
    e.date_start, e.in_lap_start, e.usual_lap_s
),

stops as (
  select session_key, meeting_key, driver_number, lap_number, date, lane_duration, stop_duration, false as is_estimated
  from real
  union all
  select session_key, meeting_key, driver_number, lap_number, date, lane_duration, null, true
  from missing
),

-- The stint each stop began: the next starts on the out-lap, though in some races OpenF1 has all of
-- them a lap out. The nearest stop has it.
began_stint as (
  select p.session_key, p.driver_number, p.date
  from {{ ref('stg_openf1__stints') }} as st
  join stops as p
    on p.session_key = st.session_key
    and p.driver_number = st.driver_number
    and st.lap_start between p.lap_number and p.lap_number + 2
  where st.stint_number > 1
  qualify row_number() over (
    partition by st.session_key, st.driver_number, st.stint_number
    order by abs(st.lap_start - p.lap_number - 1), p.date
  ) = 1
)

select
  p.session_key,
  p.meeting_key,
  p.driver_number,
  p.lap_number,
  p.date,
  p.lane_duration,
  p.stop_duration,
  exists (
    select 1 from began_stint as b
    where b.session_key = p.session_key and b.driver_number = p.driver_number and b.date = p.date
  ) as changed_tyres,
  p.is_estimated
from stops as p
