-- The races, sprints and qualifying sessions the reports cover, from gold_from_year on. Every other gold
-- table takes its sessions from here. Practice stays in silver.
with sessions as (
  select s.*, st.gmt_offset
  from {{ ref('sessions') }} as s
  join {{ ref('stg_openf1__sessions') }} as st using (session_key)
  where s.year >= {{ var('gold_from_year') }}
    and s.session_type in ('Race', 'Qualifying')
    -- Not yet run, or cancelled.
    and s.session_key in (select session_key from {{ ref('laps') }})
),

rounds as (
  select meeting_key, row_number() over (partition by year order by min(date_start)) as round
  from sessions
  group by year, meeting_key
)

select
  s.session_key as session_id,
  s.year,
  r.round,
  s.meeting_name as race,
  format('%d R%02d %s', s.year, r.round, s.meeting_name) as race_label,
  s.circuit_short_name as circuit,
  s.country_name as country,
  s.session_type,
  s.session_name,
  s.date_start as start_utc,
  s.gmt_offset as local_time_offset,
  round(s.wet_lap_share, 3) as wet_lap_share,
  s.timing_grade
from sessions as s
join rounds as r using (meeting_key)
