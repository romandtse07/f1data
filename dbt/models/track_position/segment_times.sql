-- Time through each corner and straight per session, driver and lap: its end crossing
-- minus its start crossing, by each of track_crossings' methods. For comparing laps.
with crossings as (
  select * from {{ ref('track_crossings') }}
  where lap_number is not null
),

-- A segment ending at the lap's length ends at the next lap's line crossing.
segments as (
  select
    meeting_key,
    method,
    segment,
    kind,
    label,
    start_m,
    end_m,
    cast(start_m as float64) as start_at_m,
    if(end_m >= lap_length_m, 0, cast(end_m as float64)) as end_at_m,
    if(end_m >= lap_length_m, 1, 0) as end_lap_offset
  from {{ source('multiviewer', 'track_segments') }}
)

select
  s.session_key,
  s.meeting_key,
  s.driver_number,
  s.lap_number,
  s.method,
  g.segment,
  g.kind,
  g.label,
  g.start_m,
  g.end_m,
  s.linear as entered_at,
  timestamp_diff(e.linear, s.linear, microsecond) / 1e6 as linear_s,
  timestamp_diff(e.speed_fit, s.speed_fit, microsecond) / 1e6 as speed_fit_s,
  timestamp_diff(e.position_fit, s.position_fit, microsecond) / 1e6 as position_fit_s
from crossings as s
inner join segments as g
  on g.meeting_key = s.meeting_key
  and g.method = s.method
  and g.start_at_m = s.at_m
inner join crossings as e
  on e.session_key = s.session_key
  and e.driver_number = s.driver_number
  and e.method = s.method
  and e.at_m = g.end_at_m
  and e.lap_number = s.lap_number + g.end_lap_offset
