-- Every race weekend OpenF1 lists, run or still to come, numbered by date. Not testing, nor what was
-- cancelled.
select
  m.meeting_key,
  m.year,
  row_number() over (partition by m.year order by min(s.date_start)) as round,
  m.meeting_name,
  m.circuit_short_name,
  m.country_name,
  logical_or(s.session_name = 'Sprint') as is_sprint_weekend,
  min({{ local_date('s.date_start', 's.gmt_offset') }}) as first_date,
  max(if(s.session_name = 'Race', {{ local_date('s.date_start', 's.gmt_offset') }}, null)) as race_date
from {{ ref('stg_openf1__meetings') }} as m
join {{ ref('stg_openf1__sessions') }} as s using (meeting_key)
where not m.is_cancelled
group by m.meeting_key, m.year, m.meeting_name, m.circuit_short_name, m.country_name
having logical_or(s.session_name = 'Race')
