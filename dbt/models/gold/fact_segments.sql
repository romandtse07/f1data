-- A car through a corner or straight on a lap, one row each. Rounded, finer than the data is good to:
-- a tool that imports it stores repeated values far smaller.
select
  {{ lap_id('l.session_key', 'l.driver_number', 'l.lap_number') }} as lap_id,
  f.session_key as session_id,
  s.session_date,
  {{ entry_id('l.session_key', 'l.driver_number') }} as entry_id,
  {{ segment_id('g.meeting_key', 'g.segment_order') }} as segment_id,
  -- With dim_lap's lap_start_utc, the time to look for in a replay.
  round(timestamp_diff(f.entered_at, l.date_start, millisecond) / 1000, 1) as seconds_into_lap,
  round(f.time_s, 3) as time_s,
  round(f.field_time_s, 3) as field_time_s,
  round(f.vs_field_s, 3) as vs_field_s,
  round(f.entry_kmh, 1) as entry_kmh,
  round(f.entry_vs_field_kmh, 1) as entry_vs_field_kmh,
  round(f.min_kmh, 1) as min_kmh,
  round(f.min_vs_field_kmh, 1) as min_vs_field_kmh,
  round(f.max_kmh, 1) as max_kmh,
  round(f.max_vs_field_kmh, 1) as max_vs_field_kmh,
  round(f.exit_kmh, 1) as exit_kmh,
  round(f.exit_vs_field_kmh, 1) as exit_vs_field_kmh,
  round(f.full_throttle_share, 2) as full_throttle_share,
  f.field_cars,
  f.ahead_driver_number,
  round(f.gap_ahead_s, 1) as gap_ahead_s,
  f.is_following
from {{ ref('lap_segments') }} as f
join {{ ref('dim_session') }} as s on s.session_id = f.session_key
join {{ ref('laps') }} as l on l.lap_key = f.lap_key
join {{ ref('segments') }} as g on g.segment_key = f.segment_key
