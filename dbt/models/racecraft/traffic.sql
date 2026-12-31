-- How much of each lap, in every session, a car spent close behind another. Measured from the gaps, with no
-- estimate of the time it cost: f1data.strategy.degradation has the usual cost of a lap in traffic.
-- Behind a safety car the whole field is in traffic: pace's laps has the flags to leave that out.
with segments as (
  select
    st.session_key,
    st.meeting_key,
    st.driver_number,
    st.lap_number,
    -- No row in gaps_ahead: nobody ahead on the road for a whole lap, or this car in the pit lane.
    coalesce(g.gap_s, 999) as gap_s,
    s.session_type,
    g.ahead_lap_number < st.lap_number as behind_lapped_car
  from {{ ref('segment_times') }} as st
  join {{ ref('session_quality') }} as q using (session_key)
  join {{ ref('stg_openf1__sessions') }} as s using (session_key)
  -- A car can cross a boundary twice in a lap (a spin); segment_times has the last.
  left join (
    select * from {{ ref('gaps_ahead') }} where true
    qualify row_number() over (partition by session_key, driver_number, lap_number, segment order by crossed_at desc) = 1
  ) as g
    on g.session_key = st.session_key and g.driver_number = st.driver_number
    and g.lap_number = st.lap_number and g.segment = st.segment
  where q.grade != 'unusable'
    and st.method = '{{ var('centerline_method') }}'
)

select
  session_key,
  meeting_key,
  driver_number,
  lap_number,
  count(*) as segments,
  countif(gap_s <= {{ var('close_gap_s') }}) / count(*) as share_close,
  countif(gap_s <= {{ var('traffic_gap_s') }}) / count(*) as share_in_traffic,
  if(any_value(session_type) = 'Race',
    countif(gap_s <= {{ var('traffic_gap_s') }} and behind_lapped_car) / count(*), null) as share_behind_lapped_cars
from segments
group by 1, 2, 3, 4
