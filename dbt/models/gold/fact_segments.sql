-- A car through a corner or straight on a lap, one row each.
select
  {{ lap_id('l.session_key', 'l.driver_number', 'l.lap_number') }} as lap_id,
  f.session_key as session_id,
  s.session_date,
  {{ entry_id('l.session_key', 'l.driver_number') }} as entry_id,
  {{ segment_id('g.meeting_key', 'g.segment_order') }} as segment_id,
  -- With dim_lap's lap_start_utc, the time to look for in a replay.
  timestamp_diff(f.entered_at, l.date_start, microsecond) / 1000000 as seconds_into_lap,
  f.time_s,
  f.field_time_s,
  f.vs_field_s,
  f.entry_kmh,
  f.entry_vs_field_kmh,
  f.min_kmh,
  f.min_vs_field_kmh,
  f.max_kmh,
  f.max_vs_field_kmh,
  f.exit_kmh,
  f.exit_vs_field_kmh,
  f.full_throttle_share,
  f.field_cars,
  f.ahead_driver_number,
  f.gap_ahead_s,
  f.is_following
from {{ ref('lap_segments') }} as f
join {{ ref('dim_session') }} as s on s.session_id = f.session_key
join {{ ref('laps') }} as l on l.lap_key = f.lap_key
join {{ ref('segments') }} as g on g.segment_key = f.segment_key
