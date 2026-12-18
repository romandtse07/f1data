-- OpenF1 pit stops. In a race, lap_number is the in-lap; the out-lap is the next.
select
  session_key,
  meeting_key,
  driver_number,
  date,
  cast(json_value(payload, '$.lap_number') as int64) as lap_number,
  cast(json_value(payload, '$.pit_duration') as float64) as pit_duration,
  cast(json_value(payload, '$.lane_duration') as float64) as lane_duration,
  cast(json_value(payload, '$.stop_duration') as float64) as stop_duration
from {{ source('openf1', 'pit') }}
