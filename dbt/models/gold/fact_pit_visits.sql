-- A car's trip through the pit lane, one row each, in every session. Outside races it is mostly time in
-- the garage. OpenF1 has a few for car numbers that were in no session: those are only in silver.
select
  v.session_key as session_id,
  s.session_date,
  {{ entry_id('v.session_key', 'v.driver_number') }} as entry_id,
  coalesce(l.lap_id, 0) as lap_id,
  v.lane_in as lane_in_utc,
  v.lane_out as lane_out_utc,
  v.lane_duration_s,
  v.stop_duration_s,
  c.loss_s,
  v.changed_tyres,
  c.compound_before,
  c.compound_after,
  v.made_under,
  v.is_penalty,
  v.holds_time_penalty,
  v.is_estimated
from {{ ref('pit_visits') }} as v
join {{ ref('dim_session') }} as s on s.session_id = v.session_key
join {{ ref('dim_entry') }} as e on e.entry_id = {{ entry_id('v.session_key', 'v.driver_number') }}
left join {{ ref('dim_lap') }} as l on l.lap_id = {{ lap_id('v.session_key', 'v.driver_number', 'v.in_lap') }}
left join {{ ref('pit_loss') }} as c
  on c.session_key = v.session_key
  and c.driver_number = v.driver_number
  and c.in_lap = v.in_lap
  and v.changed_tyres
