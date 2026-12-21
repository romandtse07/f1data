-- What averaging over laps leaves of the error. Blocks of 10 consecutive laps per driver and
-- session; whole sessions of 20 laps or more. "Clean" drops laps off by more than 0.1 s, the
-- filter to use before averaging: the bias left in whole-session means comes from those laps,
-- and is mostly the same for every car in the session.
{% set method = 'speed_fit' %}
with laps as ({{ checked_laps(method) }}),

blocks as (
  select
    session_key,
    driver_number,
    count(*) as laps,
    avg(err_s) as mean_err,
    avg(if(abs(err_s) <= 0.1, err_s, null)) as clean_mean_err
  from (
    select
      *,
      div(row_number() over (partition by session_key, driver_number order by lap_number) - 1, 10) as block
    from laps
  )
  group by session_key, driver_number, block
  having laps = 10
),

sessions as (
  select
    *,
    mean_err - avg(mean_err) over (partition by session_key) as vs_session
  from (
    select
      session_key,
      driver_number,
      count(*) as laps,
      countif(abs(err_s) > 0.1) as off_laps,
      avg(err_s) as mean_err
    from laps
    group by 1, 2
    having laps >= 20
  )
)

select 'a: single lap' as what, count(*) as n,
  round(approx_quantiles(abs(err_s), 2)[offset(1)], 4) as median_abs_s,
  round(approx_quantiles(abs(err_s), 20)[offset(19)], 4) as p95_abs_s
from laps
union all
select 'b: mean of 10 laps', count(*),
  round(approx_quantiles(abs(mean_err), 2)[offset(1)], 4), round(approx_quantiles(abs(mean_err), 20)[offset(19)], 4)
from blocks
union all
select 'c: mean of 10 laps, clean', count(*),
  round(approx_quantiles(abs(clean_mean_err), 2)[offset(1)], 4), round(approx_quantiles(abs(clean_mean_err), 20)[offset(19)], 4)
from blocks
union all
select 'd: session mean', count(*),
  round(approx_quantiles(abs(mean_err), 2)[offset(1)], 4), round(approx_quantiles(abs(mean_err), 20)[offset(19)], 4)
from sessions
union all
select 'e: session mean minus the session mean of every car', count(*),
  round(approx_quantiles(abs(vs_session), 2)[offset(1)], 4), round(approx_quantiles(abs(vs_session), 20)[offset(19)], 4)
from sessions
union all
select 'f: session mean, no lap off', count(*),
  round(approx_quantiles(abs(mean_err), 2)[offset(1)], 4), round(approx_quantiles(abs(mean_err), 20)[offset(19)], 4)
from sessions
where off_laps = 0
order by 1
