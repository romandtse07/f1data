-- A lap's times, speed traps and the car's place at its end, one row a lap.
select
  {{ lap_id('l.session_key', 'l.driver_number', 'l.lap_number') }} as lap_id,
  l.session_key as session_id,
  s.session_date,
  {{ entry_id('l.session_key', 'l.driver_number') }} as entry_id,
  l.lap_duration as lap_time_s,
  l.duration_sector_1 as sector_1_s,
  l.duration_sector_2 as sector_2_s,
  l.duration_sector_3 as sector_3_s,
  l.speed_trap_kmh,
  l.speed_trap_vs_field_kmh,
  l.intermediate_1_kmh,
  l.intermediate_2_kmh,
  t.max_kmh,
  t.full_throttle_share,
  t.coast_share,
  t.brake_share,
  st.gap_ahead_avg_s,
  st.gap_ahead_min_s,
  p.position,
  p.gap_to_leader_s
from {{ ref('laps') }} as l
join {{ ref('dim_session') }} as s on s.session_id = l.session_key
left join {{ ref('lap_telemetry') }} as t using (session_key, driver_number, lap_number)
left join {{ ref('stint_laps') }} as st using (session_key, driver_number, lap_number)
left join {{ ref('lap_positions') }} as p using (session_key, driver_number, lap_number)
