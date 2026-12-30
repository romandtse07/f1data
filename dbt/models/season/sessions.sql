-- Every session, for the facts to join on session_key.
with wet as (
  select session_key, countif(is_wet) / count(*) as wet_lap_share
  from {{ ref('laps') }}
  group by 1
)

select
  s.session_key,
  s.meeting_key,
  m.year,
  m.meeting_name,
  date(m.date_start) as meeting_date,
  m.circuit_key,
  m.circuit_short_name,
  m.country_name,
  s.session_type,
  s.session_name,
  s.date_start,
  w.wet_lap_share,
  q.grade as timing_grade
from {{ ref('stg_openf1__sessions') }} as s
left join {{ ref('stg_openf1__meetings') }} as m on m.meeting_key = s.meeting_key
left join wet as w on w.session_key = s.session_key
left join {{ ref('session_quality') }} as q on q.session_key = s.session_key
