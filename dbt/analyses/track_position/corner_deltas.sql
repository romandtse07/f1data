-- How big the real differences are: segment time deltas between drivers next to each other
-- in qualifying order, on their official best laps. Set against the noise on a two-driver
-- segment delta (README) to see how many single-segment comparisons it decides.
{% set method = 'speed_fit' %}
with best as (
  select
    *,
    row_number() over (partition by session_key order by lap_duration) as position
  from (
    select l.session_key, l.driver_number, l.lap_number, l.lap_duration
    from {{ ref('stg_openf1__laps') }} as l
    inner join {{ ref('stg_openf1__sessions') }} as s using (session_key)
    where s.session_type = 'Qualifying' and l.lap_duration is not null
    qualify row_number() over (partition by l.session_key, l.driver_number order by l.lap_duration) = 1
  )
),

segments as (
  select b.session_key, b.position, t.segment, t.kind, t.{{ method }}_s as seconds
  from best as b
  inner join {{ ref('segment_times') }} as t using (session_key, driver_number, lap_number)
  where t.{{ method }}_s is not null
)

select
  a.kind,
  count(*) as deltas,
  round(approx_quantiles(abs(a.seconds - b.seconds), 4)[offset(1)], 3) as p25_s,
  round(approx_quantiles(abs(a.seconds - b.seconds), 4)[offset(2)], 3) as median_s,
  round(approx_quantiles(abs(a.seconds - b.seconds), 4)[offset(3)], 3) as p75_s,
  round(countif(abs(a.seconds - b.seconds) > 0.05) / count(*), 2) as share_over_50ms,
  round(countif(abs(a.seconds - b.seconds) > 0.1) / count(*), 2) as share_over_100ms
from segments as a
inner join segments as b
  on b.session_key = a.session_key
  and b.segment = a.segment
  and b.position = a.position + 1
group by 1
