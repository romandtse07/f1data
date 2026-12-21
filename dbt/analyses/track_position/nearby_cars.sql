-- Whether a lap's error is shared with the cars around it (same session, starting the lap
-- within window_s): if it were, deltas between them would still hold. By the lap's error.
-- same_sign: the nearby car is off the same way; abs_diff vs abs_err: what subtracting it leaves.
{% set method = 'speed_fit' %}
{% set window_s = 5 %}
with laps as ({{ checked_laps(method) }}),

pairs as (
  select a.err_s as err, b.err_s as other_err
  from laps as a
  inner join laps as b
    on b.session_key = a.session_key
    and b.driver_number != a.driver_number
    and b.started_at between timestamp_sub(a.started_at, interval {{ window_s }} second)
      and timestamp_add(a.started_at, interval {{ window_s }} second)
)

select
  case
    when abs(err) <= 0.1 then 'a: <= 0.1 s'
    when abs(err) <= 0.3 then 'b: 0.1-0.3 s'
    when abs(err) <= 1 then 'c: 0.3-1 s'
    else 'd: 1-2 s'
  end as lap_error,
  count(*) as pairs,
  round(corr(err, other_err), 2) as correlation,
  round(avg(if(sign(err) = sign(other_err), 1, 0)), 2) as same_sign,
  round(approx_quantiles(abs(err), 2)[offset(1)], 3) as median_abs_err_s,
  round(approx_quantiles(abs(err - other_err), 2)[offset(1)], 3) as median_abs_diff_s
from pairs
group by 1
order by 1
