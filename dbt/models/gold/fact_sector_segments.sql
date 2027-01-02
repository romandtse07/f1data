-- Which corners, kinks and straights are in each sector of each race's track, and how much of each.
select
  {{ sector_id('c.meeting_key', 'c.sector') }} as sector_id,
  {{ segment_id('c.meeting_key', 'c.segment_order') }} as segment_id,
  c.from_m,
  c.to_m,
  c.length_m,
  c.share_of_segment,
  c.is_cut
from {{ ref('sector_segments') }} as c
where {{ segment_id('c.meeting_key', 'c.segment_order') }} in (select segment_id from {{ ref('dim_segment') }})
