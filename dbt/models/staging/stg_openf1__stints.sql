-- OpenF1 tyre stints. lap_start and lap_end are inclusive; tyre_age_at_start is laps already on
-- the set (used in an earlier session or stint).
select
  session_key,
  meeting_key,
  cast(json_value(payload, '$.driver_number') as int64) as driver_number,
  cast(json_value(payload, '$.stint_number') as int64) as stint_number,
  cast(json_value(payload, '$.lap_start') as int64) as lap_start,
  cast(json_value(payload, '$.lap_end') as int64) as lap_end,
  json_value(payload, '$.compound') as compound,
  cast(json_value(payload, '$.tyre_age_at_start') as int64) as tyre_age_at_start
from {{ source('openf1', 'stints') }}
