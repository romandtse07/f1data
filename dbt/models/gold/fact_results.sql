-- What each car took from each session, one row each, started or not: the numbers to add up by season,
-- round, driver or team. Where it started and finished, and why it stopped, are in dim_entry.
select
  e.entry_id,
  r.session_key as session_id,
  s.session_date,
  e.points,
  c.number_of_laps as laps_completed,
  c.gap_to_leader_s as gap_to_winner_s
from {{ ref('entries') }} as r
join {{ ref('dim_entry') }} as e on e.entry_id = {{ entry_id('r.session_key', 'r.driver_number') }}
join {{ ref('dim_session') }} as s on s.session_id = r.session_key
left join {{ ref('stg_openf1__session_result') }} as c
  on c.session_key = r.session_key and c.driver_number = r.driver_number
