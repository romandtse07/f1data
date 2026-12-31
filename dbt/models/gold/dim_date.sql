-- Every day from the first season we have to the end of the last on the calendar, with what was on. No day
-- is left out: Power BI's date table and dbt's time spine both need them all.
with weekends as (
  select * from {{ ref('race_weekends') }}
),

tests as (
  select * from {{ ref('testing') }}
),

days as (
  select day
  from unnest(generate_date_array(
    (select date(extract(year from min(date_start)), 1, 1) from {{ ref('stg_openf1__sessions') }}),
    (select date(extract(year from max(date_start)), 12, 31) from {{ ref('stg_openf1__sessions') }})
  )) as day
),

-- The race before each day and the one after, race day itself being both.
between_races as (
  select
    d.day,
    max(if(w.race_date <= d.day, w.race_date, null)) as last_race,
    min(if(w.race_date >= d.day, w.race_date, null)) as next_race
  from days as d
  cross join weekends as w
  group by 1
),

sessions as (
  select
    {{ local_date('s.date_start', 's.gmt_offset') }} as day,
    string_agg(s.session_name, ', ' order by s.date_start) as sessions
  from {{ ref('stg_openf1__sessions') }} as s
  where s.meeting_key in (select meeting_key from weekends union all select meeting_key from tests)
  group by 1
)

select
  b.day as date,
  extract(year from b.day) as year,
  extract(month from b.day) as month,
  format_date('%B', b.day) as month_name,
  extract(isoweek from b.day) as iso_week,
  format_date('%A', b.day) as weekday,
  cast(format_date('%u', b.day) as int64) as weekday_number,
  case
    when w.meeting_key is not null then 'race weekend'
    when t.meeting_key is not null then 'testing'
    when b.last_race is null or extract(year from b.last_race) < extract(year from b.day)
      or b.next_race is null or extract(year from b.next_race) > extract(year from b.day) then 'off-season'
    when date_diff(b.next_race, b.last_race, day) > {{ var('season_break_days') }} then 'break'
    else 'between races'
  end as period,
  w.round,
  coalesce(w.meeting_name, t.meeting_name) as race,
  coalesce(
    format('%d R%02d %s', w.year, w.round, w.meeting_name),
    format('%d %s %d', t.year, t.meeting_name, t.test_number)
  ) as race_label,
  coalesce(w.circuit_short_name, t.circuit_short_name) as circuit,
  coalesce(w.country_name, t.country_name) as country,
  date_diff(b.day, w.first_date, day) + 1 as weekend_day,
  w.is_sprint_weekend,
  coalesce(b.day = w.race_date, false) as is_race_day,
  s.sessions,
  date_diff(b.day, b.last_race, day) as days_since_race,
  date_diff(b.next_race, b.day, day) as days_to_race
from between_races as b
left join weekends as w on b.day between w.first_date and w.race_date
left join tests as t on b.day between t.first_date and t.last_date
left join sessions as s on s.day = b.day
