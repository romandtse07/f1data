-- A penalty the stewards gave a car, one row each, in every session.
with entries as (
  select entry_id from {{ ref('dim_entry') }}
),

-- A decision in practice can name a car's race driver while another drove it: theirs is that weekend's race entry.
races as (
  select meeting_key, session_key
  from {{ ref('stg_openf1__sessions') }}
  where session_name = 'Race'
),

-- The lap the car was on as it was announced.
announced as (
  select p.penalty_id, max(l.lap_number) as lap_number
  from {{ ref('penalties') }} as p
  join {{ ref('laps') }} as l
    on l.session_key = p.session_key and l.driver_number = p.driver_number and l.date_start <= p.imposed_at
  where not p.imposed_after_session
  group by 1
)

select
  p.penalty_id,
  p.session_key as session_id,
  s.session_date,
  coalesce(e.entry_id, r.entry_id) as entry_id,
  coalesce({{ lap_id('p.session_key', 'p.driver_number', 'a.lap_number') }}, 0) as lap_id,
  p.penalty_type,
  p.reason,
  p.penalty_seconds,
  p.grid_places,
  p.penalty_points,
  p.fine_eur,
  p.laps_deducted,
  p.is_suspended,
  p.served_how,
  p.seconds_held_in_pit,
  p.seconds_added_to_result,
  p.imposed_at as announced_at_utc,
  p.document is not null as is_document_only
from {{ ref('penalties') }} as p
join {{ ref('dim_session') }} as s on s.session_id = p.session_key
left join entries as e on e.entry_id = {{ entry_id('p.session_key', 'p.driver_number') }}
left join races as rs on rs.meeting_key = p.meeting_key
left join entries as r on r.entry_id = {{ entry_id('rs.session_key', 'p.driver_number') }}
left join announced as a on a.penalty_id = p.penalty_id
