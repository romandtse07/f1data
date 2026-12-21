-- OpenF1 laps with the payload fields the track_position models use.
select
  session_key,
  meeting_key,
  driver_number,
  cast(json_value(payload, '$.lap_number') as int64) as lap_number,
  timestamp(json_value(payload, '$.date_start')) as date_start,
  cast(json_value(payload, '$.lap_duration') as float64) as lap_duration,
  cast(json_value(payload, '$.duration_sector_1') as float64) as duration_sector_1,
  cast(json_value(payload, '$.duration_sector_2') as float64) as duration_sector_2,
  cast(json_value(payload, '$.duration_sector_3') as float64) as duration_sector_3,
  cast(json_value(payload, '$.i1_speed') as int64) as i1_speed,
  cast(json_value(payload, '$.i2_speed') as int64) as i2_speed,
  cast(json_value(payload, '$.st_speed') as int64) as st_speed,
  cast(json_value(payload, '$.is_pit_out_lap') as bool) as is_pit_out_lap
from {{ source('openf1', 'laps') }}
