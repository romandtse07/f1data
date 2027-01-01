-- The three sectors of each race's track and where they are. Every race has its three, also where the track or the
-- lines aren't known. 0 is for a point of the track in no known sector. What is in a sector is in fact_sector_segments.
with meetings as (
  select s.meeting_key, any_value(d.circuit) as circuit, any_value(d.race_label) as race_label
  from {{ ref('sessions') }} as s
  join {{ ref('dim_session') }} as d on d.session_id = s.session_key
  group by 1
),

layouts as (
  select meeting_key, any_value(layout_year) as layout_year
  from {{ ref('segments') }}
  group by 1
)

select
  {{ sector_id('m.meeting_key', 'n') }} as sector_id,
  m.race_label,
  m.circuit,
  y.layout_year,
  n as sector_number,
  format('Sector %d', n) as sector,
  l.start_m,
  l.end_m,
  l.end_m - l.start_m as length_m,
  l.laps as line_laps,
  l.sessions as line_sessions,
  l.lap_spread_m as line_lap_spread_m,
  l.session_spread_m as line_session_spread_m,
  l.is_from_wet_laps as is_line_from_wet_laps
from meetings as m
cross join unnest([1, 2, 3]) as n
left join layouts as y on y.meeting_key = m.meeting_key
left join {{ ref('sector_lines') }} as l on l.meeting_key = m.meeting_key and l.sector = n
union all
select 0, null, null, null, 0, 'Unknown', null, null, null, null, null, null, null, null
