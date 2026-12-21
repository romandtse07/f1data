-- How often crossings put two qualifiers in the wrong order, by their official gap (each
-- driver's best lap_duration in the session; Q1-Q3 knockout ignored). same_lap times each
-- driver's official best lap by crossings: timing error alone. best_lap takes each driver's
-- best crossing lap: also laps crossings can't time (about one official best in ten), as using
-- crossings alone would. The 'pole' row: share of sessions whose fastest driver differs.
{% set method = 'speed_fit' %}
with timed as ({{ checked_laps(method) }}),

official as (
  select l.session_key, l.driver_number, l.lap_number, l.lap_duration
  from {{ ref('stg_openf1__laps') }} as l
  inner join {{ ref('stg_openf1__sessions') }} as s using (session_key)
  where s.session_type = 'Qualifying' and l.lap_duration is not null
  qualify row_number() over (partition by l.session_key, l.driver_number order by l.lap_duration) = 1
),

drivers as (
  select
    o.*,
    t.crossing_s as same_lap,
    b.best_lap
  from official as o
  left join timed as t using (session_key, driver_number, lap_number)
  left join (
    select session_key, driver_number, min(crossing_s) as best_lap
    from timed
    group by 1, 2
  ) as b using (session_key, driver_number)
),

pairs as (
  select
    r.lap_duration - p.lap_duration as gap,
    p.same_lap - r.same_lap as same_lap_gap,
    p.best_lap - r.best_lap as best_lap_gap
  from drivers as p
  inner join drivers as r
    on r.session_key = p.session_key
    and r.lap_duration > p.lap_duration
),

poles as (
  select
    session_key,
    logical_and(same_lap is not null) as all_timed,
    array_agg(driver_number order by lap_duration limit 1)[offset(0)] as official,
    array_agg(driver_number order by coalesce(same_lap, cast("+inf" as float64)) limit 1)[offset(0)] as by_same_lap,
    array_agg(driver_number order by coalesce(best_lap, cast("+inf" as float64)) limit 1)[offset(0)] as by_best_lap
  from drivers
  group by 1
)

select
  case
    when gap < 0.05 then 'a: < 0.05 s'
    when gap < 0.1 then 'b: 0.05-0.1 s'
    when gap < 0.2 then 'c: 0.1-0.2 s'
    when gap < 0.5 then 'd: 0.2-0.5 s'
    else 'e: >= 0.5 s'
  end as official_gap,
  count(*) as pairs,
  round(countif(same_lap_gap > 0) / countif(same_lap_gap is not null), 3) as flipped_same_lap,
  round(countif(best_lap_gap > 0) / countif(best_lap_gap is not null), 3) as flipped_best_lap
from pairs
group by 1
union all
select
  'f: pole',
  count(*),
  round(countif(all_timed and by_same_lap != official) / countif(all_timed), 3),
  round(countif(by_best_lap != official) / count(*), 3)
from poles
order by 1
