-- Every pit lane visit: OpenF1's own rows, and for races and sprints the ones it is missing (all of
-- them before Spain 2023), from the out-lap each leaves in the laps. For those the times are
-- estimates: how long after the out-lap's start a car leaves the lane, and how long it is in it,
-- as is usual at the circuit. A car that came in to retire has no out-lap, so stays missing.
with real as (
  select
    p.session_key,
    p.meeting_key,
    p.driver_number,
    p.lap_number,
    p.date,
    p.lane_duration,
    p.stop_duration,
    m.circuit_key,
    s.session_type
  from {{ ref('stg_openf1__pit') }} as p
  left join {{ ref('stg_openf1__sessions') }} as s using (session_key)
  left join {{ ref('stg_openf1__meetings') }} as m on m.meeting_key = p.meeting_key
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
    lead(l.date_start) over w as next_start,
    m.circuit_key
  from {{ ref('stg_openf1__laps') }} as l
  join {{ ref('stg_openf1__sessions') }} as s using (session_key)
  left join {{ ref('stg_openf1__meetings') }} as m on m.meeting_key = l.meeting_key
  where s.session_type = 'Race'
  window w as (partition by l.session_key, l.driver_number order by l.lap_number)
),

out_laps as (
  select
    l.session_key,
    l.meeting_key,
    l.driver_number,
    l.lap_number,
    l.date_start,
    l.circuit_key,
    -- The stop on record that led to it, by time: its lap_number can be wrong.
    max(p.date) as left_at,
    max_by(p.lane_duration, p.date) as lane_duration
  from laps as l
  left join real as p
    on p.session_key = l.session_key
    and p.driver_number = l.driver_number
    and p.date > l.in_lap_start
    and (p.date < l.next_start or l.next_start is null)
  where l.is_out_lap and l.date_start is not null
  group by 1, 2, 3, 4, 5, 6
),

-- Stops under a red flag last as long as it does, so only ordinary ones.
usual as (
  select
    circuit_key,
    approx_quantiles(timestamp_diff(left_at, date_start, millisecond), 2)[offset(1)] as exit_after_ms,
    approx_quantiles(lane_duration, 2)[offset(1)] as lane_duration
  from out_laps
  where lane_duration < {{ var('pit_usual_max_s') }}
  group by 1
),

missing as (
  select
    o.session_key,
    o.meeting_key,
    o.driver_number,
    o.lap_number - 1 as lap_number,
    timestamp_add(o.date_start, interval coalesce(u.exit_after_ms, 0) millisecond) as date,
    coalesce(u.lane_duration, {{ var('pit_lane_default_s') }}) as lane_duration
  from out_laps as o
  left join usual as u using (circuit_key)
  where o.left_at is null
),

stops as (
  select session_key, meeting_key, driver_number, lap_number, date, lane_duration, stop_duration, false as is_estimated
  from real
  union all
  select session_key, meeting_key, driver_number, lap_number, date, lane_duration, null, true
  from missing
)

select
  p.session_key,
  p.meeting_key,
  p.driver_number,
  p.lap_number,
  p.date,
  p.lane_duration,
  p.stop_duration,
  -- The next stint starts on the out-lap, though in some races OpenF1 has all of them a lap out.
  exists (
    select 1 from {{ ref('stg_openf1__stints') }} as st
    where st.session_key = p.session_key
      and st.driver_number = p.driver_number
      and st.stint_number > 1
      and st.lap_start between p.lap_number and p.lap_number + 2
  ) as changed_tyres,
  p.is_estimated
from stops as p
