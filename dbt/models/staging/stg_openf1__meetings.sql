-- OpenF1 meetings, payload parsed.
select
  meeting_key,
  year,
  json_value(payload, '$.meeting_name') as meeting_name,
  timestamp(json_value(payload, '$.date_start')) as date_start,
  timestamp(json_value(payload, '$.date_end')) as date_end
from {{ source('openf1', 'meetings') }}
