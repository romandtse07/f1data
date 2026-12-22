-- One row per lap of a race, sprint or practice session that falls in a known tyre stint: the
-- tyre (compound, age), the lap's place in the race, what it was run in (gap to the car ahead,
-- weather) and how it was driven (lap_telemetry). is_green marks the laps a degradation fit can
-- use: racing laps, not lap 1, in- or out-laps, neutralised or wet ones.
with sessions as (
  select
    session_key,
    meeting_key,
    session_type,
    session_name,
    extract(year from date_start) as year
  from {{ ref('stg_openf1__sessions') }}
  -- Testing days are session_type 'Practice' too, named 'Day 1' and so on.
  where session_type = 'Race' or (session_type = 'Practice' and session_name like 'Practice%')
),

laps as (
  select
    l.*,
    s.session_type,
    timestamp_add(l.date_start, interval cast(l.lap_duration * 1e6 as int64) microsecond) as date_end,
    max(l.lap_number) over (partition by l.session_key) as session_laps
  from {{ ref('stg_openf1__laps') }} as l
  join sessions as s using (session_key)
),

in_laps as (
  select distinct session_key, driver_number, lap_number
  from {{ ref('stg_openf1__pit') }}
),

-- Gap samples take the lap of the last lap start before them, as in lap_telemetry.
gap_events as (
  select session_key, driver_number, date_start as date, 0 as ord, lap_number, date_end,
    cast(null as float64) as interval_s
  from laps
  where date_start is not null and session_type = 'Race'
  union all
  select session_key, driver_number, date, 1, null, null, interval_s
  from {{ ref('stg_openf1__intervals') }}
),

gaps as (
  select
    session_key,
    driver_number,
    lap as lap_number,
    avg(interval_s) as gap_ahead_avg_s,
    min(interval_s) as gap_ahead_min_s
  from (
    select
      *,
      last_value(lap_number ignore nulls) over w as lap,
      last_value(date_end ignore nulls) over w as lap_end
    from gap_events
    window w as (partition by session_key, driver_number order by date, ord rows unbounded preceding)
  )
  where ord = 1 and lap is not null and date < lap_end
  group by 1, 2, 3
),

weather as (
  select
    session_key,
    date,
    lead(date) over (partition by session_key order by date) as next_date,
    track_temperature,
    air_temperature,
    rainfall
  from {{ ref('stg_openf1__weather') }}
)

select
  s.session_key,
  s.meeting_key,
  m.circuit_key,
  m.circuit_short_name,
  s.year,
  s.session_type,
  s.session_name,
  l.driver_number,
  d.name_acronym,
  d.team_name,
  st.stint_number,
  st.compound,
  l.lap_number,
  -- A stint OpenF1 gives no starting age is taken as a new set.
  coalesce(st.tyre_age_at_start, 0) + l.lap_number - st.lap_start as tyre_age,
  l.lap_number - st.lap_start + 1 as stint_lap,
  st.lap_end - st.lap_start + 1 as stint_length,
  l.session_laps,
  l.lap_duration,
  l.date_start,
  coalesce(l.is_pit_out_lap, false) as is_pit_out_lap,
  p.lap_number is not null as is_in_lap,
  coalesce(n.is_neutralised, false) as is_neutralised,
  g.gap_ahead_avg_s,
  g.gap_ahead_min_s,
  t.full_throttle_share,
  t.coast_share,
  t.brake_share,
  w.track_temperature,
  w.air_temperature,
  coalesce(w.rainfall, false) as rainfall,
  coalesce(l.lap_duration is not null
    and l.lap_number > 1
    and not coalesce(l.is_pit_out_lap, false)
    and p.lap_number is null
    and not coalesce(n.is_neutralised, false)
    and not coalesce(w.rainfall, false)
    and st.compound in ('SOFT', 'MEDIUM', 'HARD'), false) as is_green
from laps as l
join sessions as s using (session_key)
left join {{ ref('stg_openf1__meetings') }} as m on m.meeting_key = s.meeting_key
join {{ ref('stg_openf1__stints') }} as st
  on st.session_key = l.session_key
  and st.driver_number = l.driver_number
  -- A stint still running has no lap_end yet.
  and l.lap_number between st.lap_start and coalesce(st.lap_end, l.lap_number)
left join {{ ref('stg_openf1__drivers') }} as d
  on d.session_key = l.session_key and d.driver_number = l.driver_number
left join in_laps as p
  on p.session_key = l.session_key and p.driver_number = l.driver_number and p.lap_number = l.lap_number
left join {{ ref('neutralised_laps') }} as n
  on n.session_key = l.session_key and n.lap_number = l.lap_number
left join gaps as g
  on g.session_key = l.session_key and g.driver_number = l.driver_number and g.lap_number = l.lap_number
left join {{ ref('lap_telemetry') }} as t
  on t.session_key = l.session_key and t.driver_number = l.driver_number and t.lap_number = l.lap_number
left join weather as w
  on w.session_key = l.session_key
  and l.date_start >= w.date
  and (l.date_start < w.next_date or w.next_date is null)
-- Practice stints sometimes overlap by a lap: the later stint keeps it. In a race an overlap
-- would be the in-lap, which belongs to the stint it ends (none seen, 2024-26).
qualify row_number() over (
  partition by l.session_key, l.driver_number, l.lap_number
  order by if(s.session_type = 'Race', st.stint_number, -st.stint_number)
) = 1
