-- Jolpica race results, payload parsed and typed (Jolpica sends every value as a string).
select
  season,
  round,
  driver_id,
  constructor_id,
  concat(json_value(payload, '$.Driver.givenName'), ' ', json_value(payload, '$.Driver.familyName')) as driver_name,
  json_value(payload, '$.Driver.nationality') as driver_nationality,
  date(json_value(payload, '$.Driver.dateOfBirth')) as date_of_birth,
  json_value(payload, '$.Constructor.name') as constructor_name,
  json_value(payload, '$.Constructor.nationality') as constructor_nationality,
  safe_cast(json_value(payload, '$.number') as int64) as car_number,
  safe_cast(json_value(payload, '$.grid') as int64) as grid,
  safe_cast(json_value(payload, '$.position') as int64) as position,
  json_value(payload, '$.positionText') as position_text,
  cast(json_value(payload, '$.points') as float64) as points,
  safe_cast(json_value(payload, '$.laps') as int64) as laps,
  json_value(payload, '$.status') as status,
  safe_cast(json_value(payload, '$.FastestLap.rank') as int64) as fastest_lap_rank
from {{ source('jolpica', 'results') }}
