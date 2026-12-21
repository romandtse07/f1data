-- Whether crossings favour any team: the mean lap error per team and season, minus that
-- session's mean (what a team-vs-field comparison sees), on clean laps (off by 0.1 s or less).
-- Random error averages away over this many laps; a team-level offset here would not.
{% set method = 'speed_fit' %}
with laps as (
  select
    l.*,
    d.team_name,
    extract(year from l.started_at) as season,
    l.err_s - avg(l.err_s) over (partition by l.session_key) as vs_session
  from ({{ checked_laps(method, max_off_s=0.1) }}) as l
  inner join {{ ref('stg_openf1__drivers') }} as d using (session_key, driver_number)
)

select
  season,
  team_name,
  count(*) as laps,
  round(avg(vs_session) * 1000, 1) as mean_vs_session_ms,
  round(stddev(vs_session) / sqrt(count(*)) * 1000, 1) as standard_error_ms
from laps
group by 1, 2
order by 1, abs(avg(vs_session)) desc
