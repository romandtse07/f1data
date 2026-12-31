-- A car close behind another for laps on end, for the place: each battle twice, once for each car, so
-- that a team can be picked whichever side it was on.
select
  b.session_key as session_id,
  s.session_date,
  format('%d-%d-%d-%d', b.session_key, b.chaser_driver_number, b.defender_driver_number, b.first_lap) as battle_id,
  {{ entry_id('b.session_key', 'car.driver_number') }} as entry_id,
  coalesce(l.lap_id, 0) as lap_id,
  car.role,
  o.name_acronym as other_driver,
  o.team_name as other_team,
  b.first_lap,
  b.last_lap,
  b.laps,
  b.started_at as started_at_utc,
  b.ended_at as ended_at_utc,
  b.min_gap_s,
  b.avg_gap_s,
  b.battle_outcome,
  b.battle_context,
  b.defender_chasing_share,
  b.chaser_chased_share,
  b.avg_train_size,
  b.chaser_compound,
  b.defender_compound,
  b.chaser_tyre_age,
  b.defender_tyre_age
from {{ ref('battles') }} as b
cross join unnest([
  struct(b.chaser_driver_number as driver_number, b.defender_driver_number as other_driver_number, 'chaser' as role),
  struct(b.defender_driver_number, b.chaser_driver_number, 'defender')
]) as car
join {{ ref('dim_session') }} as s on s.session_id = b.session_key
left join {{ ref('entries') }} as o
  on o.session_key = b.session_key and o.driver_number = car.other_driver_number
left join {{ ref('dim_lap') }} as l
  on l.lap_id = {{ lap_id('b.session_key', 'car.driver_number', 'b.first_lap') }}
