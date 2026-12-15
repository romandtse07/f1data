-- One row per meeting and centerline method: the centerline as ordered arrays and the segment
-- boundaries, as the crossing_times UDF takes them. line_hash changes with either, so
-- track_crossings_raw retimes a meeting's sessions when its layout is redone.
with centerline as (
  select
    meeting_key,
    method,
    array_agg(x_m order by point) as cx,
    array_agg(y_m order by point) as cy,
    array_agg(s_m order by point) as cs,
    array_agg(heading_rad order by point) as ch,
    any_value(lap_length_m) as lap_length
  from {{ source('multiviewer', 'track_centerline') }}
  group by meeting_key, method
),

-- Segments tile the lap, so their starts are every boundary; the last end is the first start again.
boundaries as (
  select
    meeting_key,
    method,
    array_agg(distinct cast(start_m as float64) order by cast(start_m as float64)) as at_m
  from {{ source('multiviewer', 'track_segments') }}
  group by meeting_key, method
)

select
  c.meeting_key,
  c.method,
  c.cx,
  c.cy,
  c.cs,
  c.ch,
  c.lap_length,
  b.at_m,
  farm_fingerprint(to_json_string(struct(c.cx, c.cy, c.cs, c.ch, c.lap_length, b.at_m))) as line_hash
from centerline as c
inner join boundaries as b on b.meeting_key = c.meeting_key and b.method = c.method
