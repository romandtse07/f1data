-- Which corners, kinks and straights are in each sector of a meeting's track, and how much of each: a sector line
-- can cut one in two, which then has a row in both sectors.
with overlaps as (
  select
    g.segment_key,
    g.meeting_key,
    l.sector,
    g.segment_order,
    g.kind,
    g.label,
    g.corner_name,
    g.speed_class,
    greatest(g.start_m, l.start_m) as from_m,
    least(g.end_m, l.end_m) as to_m,
    g.length_m as segment_length_m,
    -- Not by counting its rows: with one of the lines unknown, a cut segment has only one.
    g.start_m < l.start_m or g.end_m > l.end_m as is_cut
  from {{ ref('segments') }} as g
  join {{ ref('sector_lines') }} as l
    on l.meeting_key = g.meeting_key
    and l.start_m < g.end_m
    and l.end_m > g.start_m
)

select
  * except (is_cut),
  to_m - from_m as length_m,
  safe_divide(to_m - from_m, segment_length_m) as share_of_segment,
  is_cut
from overlaps
