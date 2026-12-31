-- Every place a car won or lost in a race or sprint, a row each: race_ledger, with what
-- position_change_context makes of it alongside.
select
  p.change_id,
  p.session_key as session_id,
  s.session_date,
  {{ entry_id('p.session_key', 'p.driver_number') }} as entry_id,
  coalesce({{ segment_id('p.meeting_key', 'p.pass_segment') }}, 0) as segment_id,
  coalesce(l.lap_id, 0) as lap_id,
  p.changed_at as changed_at_utc,
  p.places,
  p.other_name_acronym as other_driver,
  p.other_team_name as other_team,
  p.reason,
  p.sub_reason,
  c.context,
  c.passed_incident_fault,
  c.passed_incident_at as passed_incident_at_utc,
  c.is_neutralised,
  c.passed_holding_time_penalty,
  c.passed_pace_vs_own,
  c.passing_stops,
  c.passed_stops,
  c.passing_stop_under,
  c.passed_stop_under,
  c.passing_stop_at as passing_stop_at_utc,
  c.passed_stop_at as passed_stop_at_utc,
  c.stop_laps_apart,
  c.passing_compound,
  c.passed_compound,
  c.passing_tyre_age,
  c.passed_tyre_age,
  c.gap_before_s,
  c.regained_at as regained_at_utc,
  c.passed_at_once,
  c.is_doubtful,
  p.pass_located_by as located_by,
  p.source
from {{ ref('race_ledger') }} as p
join {{ ref('dim_session') }} as s on s.session_id = p.session_key
join {{ ref('position_change_context') }} as c using (change_id)
left join {{ ref('dim_lap') }} as l
  on l.lap_id = {{ lap_id('p.session_key', 'p.driver_number', 'p.lap_number') }}
