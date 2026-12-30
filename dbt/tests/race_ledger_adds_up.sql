{{ config(severity='warn', meta={'dimension': 'consistency'}) }}
-- Classified cars whose places in race_ledger don't lead from the grid to the classification. No change
-- is made from the classification, so this is a real check: a penalty we don't have, or timing data
-- that is off.
with places as (
  select session_key, driver_number, sum(places) as places
  from {{ ref('race_ledger') }}
  group by 1, 2
)

select r.session_key, r.driver_number, e.grid_position, r.position as finish_position, coalesce(p.places, 0) as places
from {{ ref('stg_openf1__session_result') }} as r
join {{ ref('race_ends') }} as e using (session_key, driver_number)
left join places as p using (session_key, driver_number)
where r.position is not null
  and e.grid_position - r.position != coalesce(p.places, 0)
