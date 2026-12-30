{{ config(severity='warn', meta={'dimension': 'accuracy'}) }}
-- gaps_ahead against OpenF1's intervals, its own measure of the gap to the car ahead, just after
-- each boundary. Lists races where the middle difference is too large.
with compared as (
  select g.session_key, g.gap_s - i.interval_s as diff_s
  from {{ ref('gaps_ahead') }} as g
  join {{ ref('stg_openf1__intervals') }} as i
    on i.session_key = g.session_key
    and i.driver_number = g.driver_number
    and i.date between g.crossed_at and timestamp_add(g.crossed_at, interval 5 second)
  where g.ahead_lap_number = g.lap_number
    and g.lap_number > 1
    and i.interval_s is not null
    -- One segment is plenty.
    and g.segment = 1
  qualify row_number() over (
    partition by g.session_key, g.driver_number, g.crossed_at order by i.date
  ) = 1
)

select session_key, count(*) as n, approx_quantiles(abs(diff_s), 2)[offset(1)] as median_diff_s
from compared
group by 1
having median_diff_s > {{ var('gaps_max_median_diff_s') }}
