-- OpenF1 meetings, payload parsed.
select
  meeting_key,
  year,
  json_value(payload, '$.meeting_name') as meeting_name,
  cast(json_value(payload, '$.circuit_key') as int64) as circuit_key,
  json_value(payload, '$.circuit_short_name') as circuit_short_name,
  timestamp(json_value(payload, '$.date_start')) as date_start,
  timestamp(json_value(payload, '$.date_end')) as date_end
from {{ source('openf1', 'meetings') }}
