-- One row per penalty the stewards gave a car in the session, with how it was served and so
-- whether it cost lap time (served in the pits) or was added to the result.
with messages as (
  select
    *,
    cars[safe_offset(0)].driver_number as driver_number,
    cars[safe_offset(0)].name_acronym as name_acronym
  from {{ ref('steward_messages') }}
  -- Support-series cars share the race control feed; they aren't in the session.
  where kind in ('penalty', 'penalty_served') and cars[safe_offset(0)].in_session
),

-- A car's k-th "PENALTY SERVED" of a type and length answers its k-th penalty of that type and length.
ranked as (
  select
    *,
    row_number() over (
      partition by kind, session_key, driver_number, penalty_type, coalesce(penalty_seconds, -1)
      order by date
    ) as k
  from messages
),

imposed as (
  select
    p.message_id,
    p.session_key,
    p.meeting_key,
    p.driver_number,
    p.name_acronym,
    p.date as imposed_at,
    p.race_lap_number as imposed_race_lap,
    p.penalty_type,
    p.penalty_seconds,
    p.reason,
    p.incident_time,
    p.message,
    s.date as served_message_at,
    s.message_id as served_message_id
  from ranked as p
  left join ranked as s
    on s.kind = 'penalty_served'
    and s.session_key = p.session_key
    and s.driver_number = p.driver_number
    and s.penalty_type = p.penalty_type
    and coalesce(s.penalty_seconds, -1) = coalesce(p.penalty_seconds, -1)
    and s.k = p.k
  where p.kind = 'penalty'
),

-- The lap the car was on when the penalty came.
lap_at_imposition as (
  select i.message_id, max(l.lap_number) as car_lap
  from imposed as i
  join {{ ref('stg_openf1__laps') }} as l
    on l.session_key = i.session_key
    and l.driver_number = i.driver_number
    and l.date_start <= i.imposed_at
  group by i.message_id
),

-- The car's first stop after the penalty: where a time penalty is served if the car stops
-- again, and the lane a drive-through or stop-go goes down. With a "PENALTY SERVED" message, the
-- stop must come before it (with slack: the message can lead the pit record's time). Without
-- one, a drive-through or stop-go must be taken within the regulations' limit (var
-- penalty_serve_laps), so a later stop is an ordinary one and the penalty went on the race time.
serving_stop as (
  select
    i.message_id,
    pit.lap_number,
    pit.lane_duration,
    pit.stop_duration
  from imposed as i
  left join lap_at_imposition as li using (message_id)
  join {{ ref('stg_openf1__pit') }} as pit
    on pit.session_key = i.session_key
    and pit.driver_number = i.driver_number
    and pit.date > i.imposed_at
    and (i.served_message_at is null or pit.date <= timestamp_add(i.served_message_at, interval 2 minute))
  where i.penalty_type in ('time', 'drive_through', 'stop_go')
    and not (
      i.penalty_type in ('drive_through', 'stop_go') and i.served_message_at is null
      and pit.lap_number > li.car_lap + {{ var('penalty_serve_laps') }}
    )
  qualify row_number() over (partition by i.message_id order by pit.date) = 1
),

served as (
  select
    i.*,
    ses.session_type,
    ses.session_name,
    i.imposed_at > ses.date_end as imposed_after_session,
    stop.lap_number as in_lap_number,
    stop.lane_duration,
    stop.stop_duration,
    case
      when i.penalty_type in ('reprimand', 'warning') then 'not_served'
      when i.penalty_type in ('black_flag', 'disqualified') then 'disqualified'
      -- A "PENALTY SERVED" message with no stop on record is still served; its laps stay unknown.
      when (stop.lap_number is not null or i.served_message_id is not null) and i.penalty_type = 'time'
        then 'pit_stop'
      when stop.lap_number is not null or i.served_message_id is not null then 'pit_lane'
      else 'race_time'
    end as served_how
  from imposed as i
  join {{ ref('stg_openf1__sessions') }} as ses using (session_key)
  left join serving_stop as stop using (message_id)
)

select
  message_id as penalty_id,
  session_key,
  meeting_key,
  session_type,
  session_name,
  driver_number,
  name_acronym,
  penalty_type,
  penalty_seconds,
  reason,
  incident_time,
  imposed_at,
  imposed_race_lap,
  imposed_after_session,
  served_how,
  served_message_id,
  served_message_at,
  -- Served in the pits without a "PENALTY SERVED" message: the next stop, by the rules.
  served_how in ('pit_stop', 'pit_lane') and served_message_id is null as served_inferred,
  served_how in ('pit_stop', 'pit_lane') as affects_lap_times,
  -- The in-lap and out-lap of the serving stop: the pit lane and any stationary time fall in these.
  if(served_how in ('pit_stop', 'pit_lane'), in_lap_number, null) as in_lap_number,
  if(served_how in ('pit_stop', 'pit_lane'), in_lap_number + 1, null) as out_lap_number,
  -- Seconds stationary for the penalty, on top of any work at a time penalty's stop.
  if(served_how in ('pit_stop', 'pit_lane') and penalty_type in ('time', 'stop_go'), penalty_seconds, null)
    as seconds_held_in_pit,
  if(served_how in ('pit_stop', 'pit_lane'), lane_duration, null) as pit_lane_duration,
  if(served_how in ('pit_stop', 'pit_lane'), stop_duration, null) as stop_duration,
  -- Added to the car's race time instead: a time penalty with no stop after it. A drive-through
  -- or stop-go left unserved becomes a time penalty set by the regulations, so its seconds are null.
  if(served_how = 'race_time' and penalty_type = 'time', penalty_seconds, null) as seconds_added_to_result,
  message
from served
