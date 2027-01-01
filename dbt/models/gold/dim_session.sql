-- Every session with laps or pit visits: races, sprints, qualifying, practice and testing, all seasons. Every other
-- gold table takes its sessions from here, so nothing is left out of them that isn't left out here.
with sessions as (
  select s.*, st.gmt_offset
  from {{ ref('sessions') }} as s
  join {{ ref('stg_openf1__sessions') }} as st using (session_key)
  -- Not yet run, or cancelled.
  where s.session_key in (
    select session_key from {{ ref('laps') }}
    union distinct
    select session_key from {{ ref('pit_visits') }}
  )
)

select
  s.session_key as session_id,
  s.year,
  r.round,
  s.meeting_name as race,
  coalesce(
    format('%d R%02d %s', s.year, r.round, s.meeting_name),
    -- Testing has no round, and a season can have two tests.
    format('%d %s %d', s.year, s.meeting_name, t.test_number),
    format('%d %s', s.year, s.meeting_name)
  ) as race_label,
  s.circuit_short_name as circuit,
  s.country_name as country,
  s.session_type,
  s.session_name,
  s.date_start as start_utc,
  {{ local_date('s.date_start', 's.gmt_offset') }} as session_date,
  s.gmt_offset as local_time_offset,
  s.wet_lap_share,
  s.timing_grade,
  q.wrong_place_share,
  q.wrong_order_share,
  q.is_order_doubtful
from sessions as s
left join {{ ref('race_weekends') }} as r on r.meeting_key = s.meeting_key
left join {{ ref('testing') }} as t on t.meeting_key = s.meeting_key
left join {{ ref('place_order_quality') }} as q on q.session_key = s.session_key
