-- The corners and straights of each meeting's track, with what each corner's class was decided on.
select
  format('%d-%d', g.meeting_key, g.segment) as segment_key,
  g.meeting_key,
  m.year,
  m.circuit_short_name,
  g.layout_year,
  g.segment as segment_order,
  g.kind,
  g.label,
  c.corner_name,
  g.start_m,
  g.end_m,
  g.end_m - g.start_m as length_m,
  coalesce(c.speed_class, g.kind) as speed_class,
  c.median_min_kmh as class_min_kmh,
  if(g.kind = 'corner', {{ var('corner_slow_below_kmh') }}, null) as slow_below_kmh,
  if(g.kind = 'corner', {{ var('corner_fast_above_kmh') }}, null) as fast_above_kmh,
  c.median_full_throttle_share as class_full_throttle_share,
  c.laps as class_laps
from {{ source('track', 'segments') }} as g
left join {{ ref('stg_openf1__meetings') }} as m on m.meeting_key = g.meeting_key
left join {{ ref('corner_classes') }} as c
  on c.meeting_key = g.meeting_key and c.method = g.method and c.segment = g.segment
where g.method = '{{ var('centerline_method') }}'
