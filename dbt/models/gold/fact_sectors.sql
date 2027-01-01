-- A car's official time in each sector of a lap, three rows a lap: fact_laps' three columns, by row.
select
  {{ lap_id('l.session_key', 'l.driver_number', 'l.lap_number') }} as lap_id,
  l.session_key as session_id,
  s.session_date,
  {{ entry_id('l.session_key', 'l.driver_number') }} as entry_id,
  {{ sector_id('m.meeting_key', 't.sector') }} as sector_id,
  t.time_s
from {{ ref('laps') }} as l
join {{ ref('dim_session') }} as s on s.session_id = l.session_key
join {{ ref('sessions') }} as m on m.session_key = l.session_key
cross join unnest([
  struct(1 as sector, l.duration_sector_1 as time_s),
  struct(2 as sector, l.duration_sector_2 as time_s),
  struct(3 as sector, l.duration_sector_3 as time_s)
]) as t
