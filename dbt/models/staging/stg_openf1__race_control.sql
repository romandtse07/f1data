-- OpenF1 race control messages, payload parsed. Exact repeats of a message are kept once.
select distinct
  session_key,
  meeting_key,
  date,
  driver_number,
  cast(json_value(payload, '$.lap_number') as int64) as lap_number,
  json_value(payload, '$.category') as category,
  json_value(payload, '$.flag') as flag,
  json_value(payload, '$.scope') as scope,
  cast(json_value(payload, '$.sector') as int64) as sector,
  cast(json_value(payload, '$.qualifying_phase') as int64) as qualifying_phase,
  json_value(payload, '$.message') as message
from {{ source('openf1', 'race_control') }}
