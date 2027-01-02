-- The points that trace each race's track, in lap order, for drawing a map of it. Every point of the
-- centerline is here, each in the one segment and the one sector it falls in: from start_m, up to but not including end_m.
with meetings as (
  select
    s.meeting_key,
    any_value(d.year) as year,
    any_value(d.race_label) as race_label,
    min(d.start_utc) as first_start_utc
  from {{ ref('sessions') }} as s
  join {{ ref('dim_session') }} as d on d.session_id = s.session_key
  group by 1
),

points as (
  select *
  from {{ source('track', 'centerline') }}
  where method = '{{ var('centerline_method') }}'
),

-- Races on one layout each have an outline, metres apart: the latest is the one to draw.
shapes as (
  select
    p.meeting_key,
    row_number() over (
      partition by p.circuit_key, p.layout_year order by m.first_start_utc desc, p.meeting_key desc
    ) = 1 as is_layout_shape
  from (select distinct meeting_key, circuit_key, layout_year from points) as p
  join meetings as m using (meeting_key)
)

select
  coalesce({{ segment_id('g.meeting_key', 'g.segment_order') }}, 0) as segment_id,
  coalesce({{ sector_id('l.meeting_key', 'l.sector') }}, 0) as sector_id,
  p.meeting_key as meeting_id,
  m.year,
  m.race_label,
  s.is_layout_shape,
  p.point as point_order,
  -- The largest power of 2 that divides point_order; 0, which any does, gets the lap's largest.
  coalesce(
    nullif(p.point & -p.point, 0), max(p.point & -p.point) over (partition by p.meeting_key)
  ) as thinning_step,
  p.s_m as distance_m,
  p.lap_length_m,
  p.x_m,
  p.y_m,
  p.heading_rad,
  p.curvature
from points as p
join meetings as m on m.meeting_key = p.meeting_key
join shapes as s on s.meeting_key = p.meeting_key
left join {{ ref('segments') }} as g
  on g.meeting_key = p.meeting_key and p.s_m >= g.start_m and p.s_m < g.end_m
left join {{ ref('sector_lines') }} as l
  on l.meeting_key = p.meeting_key and p.s_m >= l.start_m and p.s_m < l.end_m
