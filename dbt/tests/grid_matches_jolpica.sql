{{ config(severity='warn', meta={'dimension': 'accuracy'}) }}
-- race_ends' grid against Jolpica's official one, by the order of every two cars. race_ledger can add
-- up from a wrong grid, so it can't tell. Grands Prix only: Jolpica's results have no sprints. A car
-- starting from the pit lane (0) is left out.
with grids as (
  select e.session_key, e.grid_position, r.grid
  from {{ ref('race_ends') }} as e
  join {{ ref('stg_openf1__sessions') }} as s using (session_key)
  join {{ ref('stg_jolpica__races') }} as j
    on abs(date_diff(j.race_date, date(s.date_start), day)) <= 1
  join {{ ref('stg_jolpica__results') }} as r
    on r.season = j.season and r.round = j.round and r.car_number = e.driver_number
  where s.session_name = 'Race' and r.grid > 0
)

select a.session_key, count(*) as pairs, countif(a.grid > b.grid) / count(*) as wrong_share
from grids as a
join grids as b on b.session_key = a.session_key and b.grid_position > a.grid_position
group by 1
having wrong_share > {{ var('grid_max_wrong_share') }}
