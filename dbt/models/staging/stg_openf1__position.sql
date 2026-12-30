-- OpenF1 places: one row each time a car's place changes, from before the start (the grid) on.
select
  session_key,
  meeting_key,
  driver_number,
  timestamp(json_value(payload, '$.date')) as date,
  cast(json_value(payload, '$.position') as int64) as position
from {{ source('openf1', 'position') }}
