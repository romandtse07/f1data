-- Each team against the field per season: time per corner by speed class, and top speed on
-- the straights and at the speed trap. Clean push laps only (is_clean_lap, within
-- push_lap_ratio of the session's fastest); every delta is against the field's median for that
-- segment in that session, then averaged, so tracks and sessions weigh in alike per corner.
-- Negative seconds = quicker than the field; positive km/h = faster.
{% set session_type = 'Qualifying' %}
with push as (
  select s.*, d.team_name, extract(year from s.entered_at) as season
  from {{ ref('segment_times') }} as s
  inner join {{ ref('stg_openf1__drivers') }} as d using (session_key, driver_number)
  inner join {{ ref('stg_openf1__sessions') }} as ss using (session_key)
  inner join (
    select session_key, min(lap_duration) as fastest from {{ ref('stg_openf1__laps') }} group by 1
  ) as f using (session_key)
  where ss.session_type = '{{ session_type }}'
    and s.is_clean_lap
    and s.lap_duration <= f.fastest * {{ var('push_lap_ratio') }}
),

deltas as (
  select
    p.season,
    p.team_name,
    coalesce(c.speed_class, p.kind) as class,
    p.speed_fit_s - percentile_cont(p.speed_fit_s, 0.5) over (partition by p.session_key, p.segment) as delta_s,
    p.max_kmh - percentile_cont(p.max_kmh, 0.5) over (partition by p.session_key, p.segment) as max_kmh_delta
  from push as p
  left join {{ ref('corner_classes') }} as c using (meeting_key, method, segment)
),

traps as (
  select
    extract(year from l.date_start) as season,
    d.team_name,
    l.st_speed - percentile_cont(l.st_speed, 0.5) over (partition by l.session_key) as st_delta
  from {{ ref('stg_openf1__laps') }} as l
  inner join {{ ref('stg_openf1__drivers') }} as d using (session_key, driver_number)
  inner join (select distinct session_key, driver_number, lap_number from push) using (session_key, driver_number, lap_number)
  where l.st_speed is not null
)

select
  season,
  team_name,
  round(avg(if(class = 'slow', delta_s, null)) * 1000, 1) as slow_corner_ms,
  round(avg(if(class = 'medium', delta_s, null)) * 1000, 1) as medium_corner_ms,
  round(avg(if(class = 'fast', delta_s, null)) * 1000, 1) as fast_corner_ms,
  round(avg(if(class = 'kink', delta_s, null)) * 1000, 1) as kink_ms,
  round(avg(if(class = 'straight', delta_s, null)) * 1000, 1) as straight_ms,
  round(avg(if(class in ('straight', 'kink'), max_kmh_delta, null)), 1) as straight_top_kmh,
  (select round(avg(st_delta), 1) from traps as t where t.season = d.season and t.team_name = d.team_name) as speed_trap_kmh
from deltas as d
group by 1, 2
order by 1, 2
