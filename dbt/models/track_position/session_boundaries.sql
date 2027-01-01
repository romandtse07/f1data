-- Whether each session's crossings were timed at the boundaries its track has now. Segments change for every
-- race at once, crossings a session at a time; until a session is timed again, its segment 7 can be another corner.
select
  c.session_key,
  any_value(c.meeting_key) as meeting_key,
  logical_and(g.segment is not null) as is_current
from (
  select distinct session_key, meeting_key, segment, at_m
  from {{ source('track', 'crossings') }}
  where method = '{{ var('centerline_method') }}'
) as c
left join {{ source('track', 'segments') }} as g
  on g.meeting_key = c.meeting_key
  and g.method = '{{ var('centerline_method') }}'
  and g.segment = c.segment
  and abs(g.start_m - c.at_m) < 0.01
group by c.session_key
