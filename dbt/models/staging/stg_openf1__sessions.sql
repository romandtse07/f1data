-- OpenF1 sessions, payload parsed.
select
  session_key,
  meeting_key,
  json_value(payload, '$.session_type') as session_type,
  json_value(payload, '$.session_name') as session_name,
  timestamp(json_value(payload, '$.date_start')) as date_start,
  timestamp(json_value(payload, '$.date_end')) as date_end
from {{ source('openf1', 'sessions') }}
