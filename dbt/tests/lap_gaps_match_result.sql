{{ config(severity='warn', meta={'dimension': 'accuracy'}) }}
-- lap_positions' gap as a car ends its last lap against the official one, for cars on the lead lap. Time penalties,
-- in fives, are only in the official one.
select *
from (
  select p.session_key, p.driver_number, p.lap_number, p.gap_to_leader_s, r.gap_to_leader_s as official_s,
    r.gap_to_leader_s - p.gap_to_leader_s as added_s
  from {{ ref('lap_positions') }} as p
  join {{ ref('stg_openf1__session_result') }} as r
    on r.session_key = p.session_key and r.driver_number = p.driver_number and r.number_of_laps = p.lap_number
  where r.gap_to_leader_s is not null
)
where abs(added_s - round(added_s / 5) * 5) > {{ var('line_clear_s') }}
