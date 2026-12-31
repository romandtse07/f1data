-- Every pre-season test OpenF1 lists, run or still to come, numbered by date: a season can have two of
-- the same name. What race_weekends leaves out, but for what was cancelled.
select
  m.meeting_key,
  m.year,
  row_number() over (partition by m.year order by min(s.date_start)) as test_number,
  m.meeting_name,
  m.circuit_short_name,
  m.country_name,
  min({{ local_date('s.date_start', 's.gmt_offset') }}) as first_date,
  max({{ local_date('s.date_start', 's.gmt_offset') }}) as last_date
from {{ ref('stg_openf1__meetings') }} as m
join {{ ref('stg_openf1__sessions') }} as s using (meeting_key)
where not m.is_cancelled
group by m.meeting_key, m.year, m.meeting_name, m.circuit_short_name, m.country_name
having not logical_or(s.session_name = 'Race')
