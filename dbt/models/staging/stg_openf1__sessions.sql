-- OpenF1 sessions, payload parsed. gmt_offset is the circuit's local time from UTC, '-05:00:00'.
select
  session_key,
  meeting_key,
  json_value(payload, '$.session_type') as session_type,
  json_value(payload, '$.session_name') as session_name,
  timestamp(json_value(payload, '$.date_start')) as date_start,
  timestamp(json_value(payload, '$.date_end')) as date_end,
  json_value(payload, '$.gmt_offset') as gmt_offset
from {{ source('openf1', 'sessions') }}
