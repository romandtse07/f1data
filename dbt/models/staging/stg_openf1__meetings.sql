-- OpenF1 meetings, payload parsed.
select
  meeting_key,
  year,
  json_value(payload, '$.meeting_name') as meeting_name,
  cast(json_value(payload, '$.circuit_key') as int64) as circuit_key,
  json_value(payload, '$.circuit_short_name') as circuit_short_name,
  timestamp(json_value(payload, '$.date_start')) as date_start,
  timestamp(json_value(payload, '$.date_end')) as date_end,
  cast(json_value(payload, '$.circuit_key') as int64) as circuit_key,
  json_value(payload, '$.circuit_short_name') as circuit_short_name,
  json_value(payload, '$.country_name') as country_name,
  coalesce(cast(json_value(payload, '$.is_cancelled') as bool), false) as is_cancelled
from {{ source('openf1', 'meetings') }}
