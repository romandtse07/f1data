-- Jolpica qualifying results, payload parsed: the order cars qualified in, not the grid after penalties.
select
  season,
  round,
  driver_id,
  constructor_id,
  concat(json_value(payload, '$.Driver.givenName'), ' ', json_value(payload, '$.Driver.familyName')) as driver_name,
  json_value(payload, '$.Driver.nationality') as driver_nationality,
  date(json_value(payload, '$.Driver.dateOfBirth')) as date_of_birth,
  json_value(payload, '$.Constructor.name') as constructor_name,
  safe_cast(json_value(payload, '$.position') as int64) as position,
  {{ lap_seconds("json_value(payload, '$.Q1')") }} as q1_s,
  {{ lap_seconds("json_value(payload, '$.Q2')") }} as q2_s,
  {{ lap_seconds("json_value(payload, '$.Q3')") }} as q3_s
from {{ source('jolpica', 'qualifying') }}
