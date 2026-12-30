-- How much of each green race lap a car spent close behind another. Measured from the gaps, with no
-- estimate of the time it cost: f1data.strategy.degradation has the usual cost of a lap in traffic.
with segments as (
  select
    st.session_key,
    st.meeting_key,
    st.driver_number,
    st.lap_number,
    -- No row in gaps_ahead: nobody ahead on the road for a whole lap.
    coalesce(g.gap_s, 999) as gap_s,
    g.ahead_lap_number < st.lap_number as behind_lapped_car
  from {{ ref('segment_times') }} as st
  join {{ ref('session_quality') }} as q using (session_key)
  join {{ ref('stint_laps') }} as l
    on l.session_key = st.session_key and l.driver_number = st.driver_number and l.lap_number = st.lap_number
  -- A car can cross a boundary twice in a lap (a spin); segment_times has the last.
  left join (
    select * from {{ ref('gaps_ahead') }} where true
    qualify row_number() over (partition by session_key, driver_number, lap_number, segment order by crossed_at desc) = 1
  ) as g
    on g.session_key = st.session_key and g.driver_number = st.driver_number
    and g.lap_number = st.lap_number and g.segment = st.segment
  where l.session_type = 'Race'
    and l.is_green
    and q.grade != 'unusable'
)

select
  session_key,
  meeting_key,
  driver_number,
  lap_number,
  count(*) as segments,
  countif(gap_s <= {{ var('close_gap_s') }}) / count(*) as share_close,
  countif(gap_s <= {{ var('traffic_gap_s') }}) / count(*) as share_in_traffic,
  countif(gap_s <= {{ var('traffic_gap_s') }} and behind_lapped_car) / count(*) as share_behind_lapped_cars
from segments
group by 1, 2, 3, 4
