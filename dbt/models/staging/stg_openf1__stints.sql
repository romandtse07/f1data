-- OpenF1 tyre stints: laps lap_start to lap_end on one set of compound.
select
  session_key,
  meeting_key,
  driver_number,
  cast(json_value(payload, '$.stint_number') as int64) as stint_number,
  cast(json_value(payload, '$.lap_start') as int64) as lap_start,
  cast(json_value(payload, '$.lap_end') as int64) as lap_end,
  json_value(payload, '$.compound') as compound,
  cast(json_value(payload, '$.tyre_age_at_start') as int64) as tyre_age_at_start
from {{ source('openf1', 'stints') }}
