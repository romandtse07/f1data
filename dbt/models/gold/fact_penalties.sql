-- A penalty the stewards gave a car, one row each, in every session.
with entries as (
  select entry_id from {{ ref('dim_entry') }}
),

-- A decision in practice can name a car's race driver while another drove it: theirs is the entry in the
-- race nearest in time, that weekend's once it is run.
stand_ins as (
  select p.penalty_id, e.entry_id
  from {{ ref('penalties') }} as p
  join {{ ref('stg_openf1__sessions') }} as s using (session_key)
  join {{ ref('stg_openf1__sessions') }} as r on r.session_name = 'Race'
  join entries as e on e.entry_id = {{ entry_id('r.session_key', 'p.driver_number') }}
  qualify row_number() over (
    partition by p.penalty_id order by abs(timestamp_diff(r.date_start, s.date_start, second)), r.session_key
  ) = 1
),

-- The lap the car was on as it was announced, if it wasn't done: a race can outlast date_end.
announced as (
  select
    p.penalty_id,
    max(if(l.date_start <= p.imposed_at, l.lap_number, null)) as lap_number
  from {{ ref('penalties') }} as p
  join {{ ref('laps') }} as l on l.session_key = p.session_key and l.driver_number = p.driver_number
  group by 1, p.imposed_at
  having max(timestamp_add(l.date_start, interval cast(l.lap_duration * 1000 as int64) millisecond)) >= p.imposed_at
)

select
  cast(p.penalty_id as string) as penalty_id,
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
left join stand_ins as r on r.penalty_id = p.penalty_id
left join announced as a on a.penalty_id = p.penalty_id
