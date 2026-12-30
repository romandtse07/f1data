-- OpenF1 overtakes: every change of place in a race or sprint, whatever caused it (pit stops,
-- lap 1, safety cars and retirements included). racecraft's position_changes says which is which.
with overtakes as (
  select
    session_key,
    meeting_key,
    timestamp(json_value(payload, '$.date')) as date,
    cast(json_value(payload, '$.overtaking_driver_number') as int64) as overtaking_driver_number,
    cast(json_value(payload, '$.overtaken_driver_number') as int64) as overtaken_driver_number,
    cast(json_value(payload, '$.position') as int64) as position
  from {{ source('openf1', 'overtakes') }}
  -- Exact repeats kept once.
  qualify row_number() over (
    partition by session_key, timestamp(json_value(payload, '$.date')),
      json_value(payload, '$.overtaking_driver_number'), json_value(payload, '$.overtaken_driver_number')
    order by cast(json_value(payload, '$.position') as int64)
  ) = 1
)

select
  *,
  -- The feed also has the two passing each other the other way at the same instant: neither says anything.
  count(distinct overtaking_driver_number) over (
    partition by session_key, date, least(overtaking_driver_number, overtaken_driver_number),
      greatest(overtaking_driver_number, overtaken_driver_number)
  ) > 1 as is_contradicted
from overtakes
