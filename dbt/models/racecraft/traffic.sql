-- How much of each green race lap a car spent close behind another, and what it cost. The cost is
-- each segment's time against the car's own in clear air (nobody within traffic_clear_s), on the
-- same compound, corrected for fuel and tyre age: how the race's clear-air times moved with the lap
-- number and the tyre's age. One lap's cost is noisy; sum or average them.
with segments as (
  select
    st.session_key,
    st.meeting_key,
    st.driver_number,
    st.lap_number,
    st.segment,
    l.compound,
    l.tyre_age,
    if(st.is_clean_lap, st.speed_fit_s, null) as seconds,
    if(st.is_clean_lap and st.speed_fit_s > 0, ln(st.speed_fit_s), null) as log_s,
    -- No row in gaps_ahead: nobody ahead on the road for a whole lap.
    coalesce(g.gap_s, 999) as gap_s,
    g.ahead_lap_number < st.lap_number as behind_lapped_car
  from {{ ref('segment_times') }} as st
  join {{ ref('session_quality') }} as q using (session_key)
  join {{ ref('stint_laps') }} as l
    on l.session_key = st.session_key and l.driver_number = st.driver_number and l.lap_number = st.lap_number
  left join {{ ref('gaps_ahead') }} as g
    on g.session_key = st.session_key and g.driver_number = st.driver_number
    and g.lap_number = st.lap_number and g.segment = st.segment
  where l.session_type = 'Race'
    and l.is_green
    and q.grade != 'unusable'
),

-- The car's own clear-air level per segment and compound.
clear_air as (
  select
    session_key,
    driver_number,
    segment,
    compound,
    avg(log_s) as mean_log_s,
    avg(lap_number) as mean_lap,
    avg(tyre_age) as mean_age
  from segments
  where log_s is not null and gap_s > {{ var('traffic_clear_s') }}
  group by 1, 2, 3, 4
  having count(*) >= {{ var('traffic_min_clear_laps') }}
),

-- Least squares per session on the clear-air times, each less its own level: the share a
-- segment's time changes per lap run (fuel, track) and per lap of tyre age.
moments as (
  select
    session_key,
    sum(x * x) as xx,
    sum(a * a) as aa,
    sum(x * a) as xa,
    sum(x * y) as xy,
    sum(a * y) as ay
  from (
    select
      s.session_key,
      s.lap_number - c.mean_lap as x,
      s.tyre_age - c.mean_age as a,
      s.log_s - c.mean_log_s as y
    from segments as s
    join clear_air as c using (session_key, driver_number, segment, compound)
    where s.log_s is not null and s.gap_s > {{ var('traffic_clear_s') }}
  )
  group by 1
),

trends as (
  select
    session_key,
    coalesce(safe_divide(xy * aa - ay * xa, xx * aa - xa * xa), 0) as per_lap,
    coalesce(safe_divide(ay * xx - xy * xa, xx * aa - xa * xa), 0) as per_tyre_lap
  from moments
),

costed as (
  select
    s.*,
    s.seconds - exp(
      c.mean_log_s
      + t.per_lap * (s.lap_number - c.mean_lap)
      + t.per_tyre_lap * (s.tyre_age - c.mean_age)
    ) as lost_s
  from segments as s
  left join clear_air as c using (session_key, driver_number, segment, compound)
  left join trends as t using (session_key)
)

select
  session_key,
  meeting_key,
  driver_number,
  lap_number,
  count(*) as segments,
  countif(gap_s <= {{ var('close_gap_s') }}) / count(*) as share_close,
  countif(gap_s <= {{ var('traffic_gap_s') }}) / count(*) as share_in_traffic,
  countif(gap_s <= {{ var('traffic_gap_s') }} and behind_lapped_car) / count(*) as share_behind_lapped_cars,
  -- Null where any of the lap's traffic can't be costed.
  if(countif(gap_s <= {{ var('traffic_gap_s') }} and lost_s is null) = 0,
    coalesce(sum(if(gap_s <= {{ var('traffic_gap_s') }}, lost_s, null)), 0), null) as traffic_cost_s,
  if(countif(gap_s <= {{ var('traffic_gap_s') }} and lost_s is null) = 0,
    coalesce(sum(if(gap_s <= {{ var('traffic_gap_s') }} and behind_lapped_car, lost_s, null)), 0), null)
    as lapped_cars_cost_s
from costed
group by 1, 2, 3, 4
