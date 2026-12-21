-- One row per championship race run, numbered in order (race_seq). The Indianapolis 500, a
-- championship round from 1950 to 1960 that the Grand Prix field didn't enter, is left out.
with run as (
  select distinct season, round from {{ ref('stg_jolpica__results') }}
)

select
  row_number() over (order by r.race_date, r.season, r.round) as race_seq,
  r.season,
  r.round,
  r.race_name,
  r.circuit_id,
  r.circuit_name,
  r.country,
  r.race_date
from {{ ref('stg_jolpica__races') }} as r
join run using (season, round)
where r.race_name != 'Indianapolis 500'
