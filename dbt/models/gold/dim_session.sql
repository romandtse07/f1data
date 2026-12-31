-- Every session with laps: races, sprints, qualifying, practice and testing, all seasons. Every other
-- gold table takes its sessions from here, so nothing is left out of them that isn't left out here.
with sessions as (
  select s.*, st.gmt_offset
  from {{ ref('sessions') }} as s
  join {{ ref('stg_openf1__sessions') }} as st using (session_key)
  -- Not yet run, or cancelled.
  where s.session_key in (select session_key from {{ ref('laps') }})
)

select
  s.session_key as session_id,
  s.year,
  r.round,
  s.meeting_name as race,
  -- Testing has no round.
  coalesce(format('%d R%02d %s', s.year, r.round, s.meeting_name), format('%d %s', s.year, s.meeting_name)) as race_label,
  s.circuit_short_name as circuit,
  s.country_name as country,
  s.session_type,
  s.session_name,
  s.date_start as start_utc,
  {{ local_date('s.date_start', 's.gmt_offset') }} as session_date,
  s.gmt_offset as local_time_offset,
  round(s.wet_lap_share, 3) as wet_lap_share,
  s.timing_grade
from sessions as s
left join {{ ref('race_weekends') }} as r using (meeting_key)
