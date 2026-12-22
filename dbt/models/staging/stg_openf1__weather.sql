-- OpenF1 weather samples, payload parsed. Temperatures in °C; rainfall is 0 or 1.
select
  session_key,
  meeting_key,
  date,
  cast(json_value(payload, '$.track_temperature') as float64) as track_temperature,
  cast(json_value(payload, '$.air_temperature') as float64) as air_temperature,
  cast(json_value(payload, '$.humidity') as float64) as humidity,
  cast(json_value(payload, '$.wind_speed') as float64) as wind_speed,
  cast(json_value(payload, '$.rainfall') as float64) > 0 as rainfall
from {{ source('openf1', 'weather') }}
