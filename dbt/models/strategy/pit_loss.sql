-- Time each race stop cost: its in-lap and out-lap against the field's median on the same two
-- laps, so a stop under a safety car or VSC (when everyone is slow) shows how cheap it was.
-- under_neutralisation marks those; a strategy uses the median of the green ones. Only visits
-- that changed tyres count (the out-lap starts a new stint): a drive-through costs less.
with laps as (
  select * from {{ ref('stint_laps') }} where session_type = 'Race'
),

-- OpenF1 sometimes sends a stop twice: one row per in-lap.
pits as (
  select *
  from {{ ref('pit_stops') }}
  qualify row_number() over (partition by session_key, driver_number, lap_number order by date) = 1
)

select
  p.session_key,
  p.meeting_key,
  il.circuit_key,
  p.driver_number,
  p.lap_number as in_lap,
  if(p.is_estimated, null, p.lane_duration) as lane_duration,
  p.stop_duration,
  il.stint_number as stint_before,
  il.compound as compound_before,
  ol.compound as compound_after,
  il.lap_duration + ol.lap_duration - (fi.field_median_s + fo.field_median_s) as loss_s,
  il.is_neutralised or ol.is_neutralised as under_neutralisation
from pits as p
join laps as il
  on il.session_key = p.session_key and il.driver_number = p.driver_number and il.lap_number = p.lap_number
join laps as ol
  on ol.session_key = p.session_key and ol.driver_number = p.driver_number and ol.lap_number = p.lap_number + 1
  and ol.stint_number <> il.stint_number
join {{ ref('neutralised_laps') }} as fi
  on fi.session_key = p.session_key and fi.lap_number = il.lap_number
join {{ ref('neutralised_laps') }} as fo
  on fo.session_key = p.session_key and fo.lap_number = ol.lap_number
