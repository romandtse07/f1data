{%- set causes = ['lap_1', 'on_track', 'on_track_offset', 'on_track_slow_car', 'pit_undercut', 'pit_overcut',
  'pit_offset', 'pit_cycle', 'penalty_served', 'penalty_at_finish', 'disqualified', 'neutralised', 'restart',
  'retirement', 'unplaced', 'incident_not_at_fault', 'incident_at_fault', 'incident_no_fault'] -%}
-- Each car's race or sprint from grid to classification, places won and lost by cause: a plain sum
-- of position_changes, by passing_cause for the car that gains and passed_cause for the one that
-- loses. grid - finish = the net_ causes + net_unexplained.
with sides as (
  select session_key, passing_driver_number as driver_number, 1 as places, passing_cause as cause,
    is_neutralised, passed_holding_time_penalty
  from {{ ref('position_changes') }}
  where passing_cause is not null
  union all
  select session_key, passed_driver_number, -1, passed_cause, is_neutralised, passed_holding_time_penalty
  from {{ ref('position_changes') }}
  where passed_cause is not null
),

totals as (
  select
    session_key,
    driver_number,
    {%- for c in causes %}
    sum(if(cause = '{{ c }}', places, 0)) as net_{{ c }},
    {%- endfor %}
    countif(cause = 'on_track' and places > 0) as on_track_passes_made,
    countif(cause = 'on_track' and places < 0) as on_track_passes_suffered,
    -- Of the pit columns, the part made while the field was slowed: a cheap stop, mostly luck.
    sum(if(starts_with(cause, 'pit_') and is_neutralised, places, 0)) as net_pit_neutralised,
    -- And the part lost in a stop that held the car for a time penalty.
    sum(if(starts_with(cause, 'pit_') and passed_holding_time_penalty and places < 0, places, 0))
      as net_own_penalty_stop,
    -- The stewards' part after the flag, by whose penalty it was.
    sum(if(cause in ('penalty_at_finish', 'disqualified') and places < 0, places, 0)) as net_after_flag_own,
    sum(if(cause in ('penalty_at_finish', 'disqualified') and places > 0, places, 0)) as net_after_flag_others,
    sum(places) as net_changes
  from sides
  group by 1, 2
),

seconds_added as (
  select session_key, driver_number, sum(seconds_added_to_result) as penalty_seconds_added
  from {{ ref('penalties') }}
  group by 1, 2
)

select
  r.session_key,
  r.meeting_key,
  m.year,
  m.meeting_name,
  s.session_name,
  s.date_start,
  r.driver_number,
  d.name_acronym,
  d.team_name,
  e.grid_position,
  -- Null for a car not classified.
  r.position as finish_position,
  r.dnf,
  r.dns,
  r.dsq,
  coalesce(t.net_lap_1, 0) as net_lap_1,
  coalesce(t.net_on_track, 0) as net_on_track,
  coalesce(t.net_on_track_offset, 0) as net_on_track_offset,
  coalesce(t.net_on_track_slow_car, 0) as net_on_track_slow_car,
  coalesce(t.net_pit_undercut, 0) as net_pit_undercut,
  coalesce(t.net_pit_overcut, 0) as net_pit_overcut,
  coalesce(t.net_pit_offset, 0) as net_pit_offset,
  coalesce(t.net_pit_cycle, 0) as net_pit_cycle,
  coalesce(t.net_penalty_served, 0) as net_penalty_served,
  coalesce(t.net_penalty_at_finish, 0) as net_penalty_at_finish,
  coalesce(t.net_disqualified, 0) as net_disqualified,
  coalesce(t.net_neutralised, 0) as net_neutralised,
  coalesce(t.net_restart, 0) as net_restart,
  coalesce(t.net_retirement, 0) as net_retirement,
  coalesce(t.net_unplaced, 0) as net_unplaced,
  coalesce(t.net_incident_not_at_fault, 0) as net_incident_not_at_fault,
  coalesce(t.net_incident_at_fault, 0) as net_incident_at_fault,
  coalesce(t.net_incident_no_fault, 0) as net_incident_no_fault,
  coalesce(t.on_track_passes_made, 0) as on_track_passes_made,
  coalesce(t.on_track_passes_suffered, 0) as on_track_passes_suffered,
  coalesce(t.net_pit_neutralised, 0) as net_pit_neutralised,
  coalesce(t.net_own_penalty_stop, 0) as net_own_penalty_stop,
  coalesce(t.net_after_flag_own, 0) as net_after_flag_own,
  coalesce(t.net_after_flag_others, 0) as net_after_flag_others,
  coalesce(sa.penalty_seconds_added, 0) as penalty_seconds_added,
  e.grid_position - r.position - coalesce(t.net_changes, 0) as net_unexplained
from {{ ref('stg_openf1__session_result') }} as r
join {{ ref('stg_openf1__sessions') }} as s using (session_key)
left join {{ ref('stg_openf1__meetings') }} as m on m.meeting_key = r.meeting_key
left join {{ ref('stg_openf1__drivers') }} as d on d.session_key = r.session_key and d.driver_number = r.driver_number
left join {{ ref('race_ends') }} as e on e.session_key = r.session_key and e.driver_number = r.driver_number
left join totals as t on t.session_key = r.session_key and t.driver_number = r.driver_number
left join seconds_added as sa on sa.session_key = r.session_key and sa.driver_number = r.driver_number
where s.session_type = 'Race'
