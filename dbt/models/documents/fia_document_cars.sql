-- One row per car an FIA document names, with the driver OpenF1 has in that car: in the
-- document's session if it names one (an FP1 rookie), else in the meeting's last session.
with drivers as (
  select session_key, meeting_key, driver_number, name_acronym, full_name, team_name
  from {{ ref('stg_openf1__drivers') }}
),

latest as (
  select * from drivers
  qualify row_number() over (partition by meeting_key, driver_number order by session_key desc) = 1
)

select
  d.document,
  d.meeting_key,
  car_number,
  position + 1 as car_position,
  -- The car a stewards' document is addressed to; other cars named are the other parties.
  coalesce(car_number = d.car, false) as is_addressed,
  coalesce(s.name_acronym, l.name_acronym) as name_acronym,
  coalesce(s.full_name, l.full_name) as full_name,
  coalesce(s.team_name, l.team_name) as team_name
from {{ ref('fia_documents') }} as d
cross join unnest(d.cars) as car_number with offset as position
left join drivers as s
  on s.session_key = d.session_key and s.driver_number = car_number
left join latest as l
  on l.meeting_key = d.meeting_key and l.driver_number = car_number
