-- Each corner of a meeting classed slow, medium or fast by the field's typical minimum speed
-- in it: the median of min_kmh over clean push laps (within push_lap_ratio of the session's
-- fastest lap) in all the meeting's sessions.
with push as (
  select
    s.*
  from {{ ref('segment_times') }} as s
  inner join (
    select session_key, min(lap_duration) as fastest
    from {{ ref('stg_openf1__laps') }}
    group by 1
  ) as f using (session_key)
  where s.kind = 'corner'
    and s.is_clean_lap
    and s.min_kmh is not null
    and s.lap_duration <= f.fastest * {{ var('push_lap_ratio') }}
)

select
  meeting_key,
  method,
  segment,
  any_value(label) as label,
  any_value(corner_name) as corner_name,
  count(*) as laps,
  approx_quantiles(min_kmh, 2)[offset(1)] as median_min_kmh,
  approx_quantiles(full_throttle_share, 2)[offset(1)] as median_full_throttle_share,
  case
    when approx_quantiles(min_kmh, 2)[offset(1)] < {{ var('corner_slow_below_kmh') }} then 'slow'
    when approx_quantiles(min_kmh, 2)[offset(1)] > {{ var('corner_fast_above_kmh') }} then 'fast'
    else 'medium'
  end as speed_class
from push
group by 1, 2, 3
