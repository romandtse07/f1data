-- OpenF1 drivers per session, payload parsed.
select
  session_key,
  meeting_key,
  driver_number,
  json_value(payload, '$.name_acronym') as name_acronym,
  json_value(payload, '$.full_name') as full_name,
  json_value(payload, '$.team_name') as team_name
from {{ source('openf1', 'drivers') }}
