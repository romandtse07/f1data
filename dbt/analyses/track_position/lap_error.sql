-- How far a lap timed by crossings (its segments summed) is from OpenF1's lap_duration, per
-- timing method. Each crossing is timed on its own, so a lap's error is two crossings' (its
-- s = 0 passes), the same as one segment's.
{% for method in ['speed_fit', 'position_fit', 'linear'] %}
select
  '{{ method }}' as method,
  count(*) as laps,
  round(approx_quantiles(abs(err_s), 2)[offset(1)], 3) as median_abs_s,
  round(avg(abs(err_s)), 3) as mae_s,
  round(approx_quantiles(abs(err_s), 20)[offset(19)], 3) as p95_abs_s,
  round(countif(abs(err_s) > 0.1) / count(*), 3) as share_over_100ms
from ({{ checked_laps(method) }})
{% if not loop.last %}union all{% endif %}
{% endfor %}
