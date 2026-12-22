-- Race laps the whole field ran slow (safety car, VSC, red flag), and the lap after (the
-- restart). A lap is neutralised when the field's median time is more than neutral_lap_ratio
-- above the session's typical lap (the 25th percentile of the per-lap medians), so the test
-- needs no race control parsing and catches neutralisations whatever the message says. Lap 1
-- never counts: the standing start makes it slow in every race.
with field as (
  select
    l.session_key,
    l.lap_number,
    approx_quantiles(l.lap_duration, 2)[offset(1)] as field_median_s
  from {{ ref('stg_openf1__laps') }} as l
  join {{ ref('stg_openf1__sessions') }} as s using (session_key)
  where s.session_type = 'Race' and l.lap_duration is not null
  group by 1, 2
),

flagged as (
  select
    *,
    lap_number > 1 and field_median_s > {{ var('neutral_lap_ratio') }}
      * percentile_cont(field_median_s, 0.25) over (partition by session_key) as is_slow
  from field
)

select
  session_key,
  lap_number,
  field_median_s,
  is_slow,
  is_slow or coalesce(lag(is_slow) over (partition by session_key order by lap_number), false)
    as is_neutralised
from flagged
