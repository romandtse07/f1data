-- Jolpica's calendar, payload parsed: every round, run or not.
select
  season,
  round,
  json_value(payload, '$.raceName') as race_name,
  circuit_id,
  json_value(payload, '$.Circuit.circuitName') as circuit_name,
  json_value(payload, '$.Circuit.Location.locality') as locality,
  json_value(payload, '$.Circuit.Location.country') as country,
  date(json_value(payload, '$.date')) as race_date
from {{ source('jolpica', 'races') }}
