-- Every place each car won or lost in a race or sprint, a row each: position_changes from both cars'
-- sides. A classified car's places add up to its grid place less its finishing place.
with sides as (
  select *, passing_driver_number as driver_number, passed_driver_number as other_driver_number,
    passing_lap as lap_number, 1 as places
  from {{ ref('position_changes') }}
  union all
  select *, passed_driver_number, passing_driver_number, passed_lap, -1
  from {{ ref('position_changes') }}
)

select
  p.change_id,
  format('%d-%d', p.session_key, p.driver_number) as entry_key,
  p.session_key,
  p.meeting_key,
  m.year,
  m.meeting_name,
  p.session_name,
  p.driver_number,
  d.name_acronym,
  d.team_name,
  p.changed_at,
  p.lap_number,
  p.places,
  p.other_driver_number,
  o.name_acronym as other_name_acronym,
  o.team_name as other_team_name,
  p.reason,
  p.sub_reason,
  format('%d-%d', p.meeting_key, p.pass_segment) as segment_key,
  p.pass_segment,
  p.pass_segment_kind,
  p.pass_segment_label,
  p.pass_located_by,
  p.source,
  r.position is not null as is_classified
from sides as p
left join {{ ref('stg_openf1__meetings') }} as m on m.meeting_key = p.meeting_key
left join {{ ref('stg_openf1__drivers') }} as d on d.session_key = p.session_key and d.driver_number = p.driver_number
left join {{ ref('stg_openf1__drivers') }} as o on o.session_key = p.session_key and o.driver_number = p.other_driver_number
left join {{ ref('stg_openf1__session_result') }} as r on r.session_key = p.session_key and r.driver_number = p.driver_number
