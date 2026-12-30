-- The corners and straights of each race's track, with what each corner's class was decided on. 0 is
-- for a change of place that couldn't be placed.
select
  {{ segment_id('g.meeting_key', 'g.segment_order') }} as segment_id,
  g.circuit_short_name as circuit,
  g.segment_order,
  g.kind,
  g.label as segment,
  g.corner_name,
  g.speed_class,
  round(g.length_m) as length_m,
  g.class_min_kmh,
  g.slow_below_kmh,
  g.fast_above_kmh,
  round(g.class_full_throttle_share, 3) as class_full_throttle_share,
  g.class_laps
from {{ ref('segments') }} as g
where g.meeting_key in (
  select s.meeting_key
  from {{ ref('sessions') }} as s
  join {{ ref('dim_session') }} as d on d.session_id = s.session_key
)
union all
select 0, null, 0, 'unknown', 'Unknown', null, 'unknown', null, null, null, null, null, null
