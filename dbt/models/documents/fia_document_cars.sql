-- One row per car an FIA document names, with the driver OpenF1 has in that car at the meeting.
with drivers as (
  select meeting_key, driver_number, name_acronym, full_name, team_name
  from {{ ref('stg_openf1__drivers') }}
  -- The latest session's entry: a car's driver can change during a meeting (FP1 rookies).
  qualify row_number() over (partition by meeting_key, driver_number order by session_key desc) = 1
)

select
  d.document,
  d.meeting_key,
  car_number,
  position + 1 as car_position,
  -- The car a stewards' document is addressed to; other cars named are the other parties.
  coalesce(car_number = d.car, false) as is_addressed,
  dr.name_acronym,
  dr.full_name,
  dr.team_name
from {{ ref('fia_documents') }} as d
cross join unnest(d.cars) as car_number with offset as position
left join drivers as dr
  on dr.meeting_key = d.meeting_key and dr.driver_number = car_number
