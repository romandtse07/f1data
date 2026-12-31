-- One row per penalty the stewards gave a car in the session, by race control's messages and
-- their documents, with how it was served and so whether it cost lap time (served in the pits)
-- or was added to the result.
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
    -- Not one that is only the circuit's usual.
    if(pit.is_estimated, null, pit.lane_duration) as lane_duration,
    pit.stop_duration
  from imposed as i
  left join lap_at_imposition as li using (message_id)
  join {{ ref('pit_stops') }} as pit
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
),

-- The stewards' documents have the penalties race control never announced: those given after a race,
-- and nearly all of qualifying's and practice's (grid places, fines, reprimands).
documented as (
  select
    ses.session_key,
    ses.meeting_key,
    ses.session_type,
    ses.session_name,
    -- With no car on the penalty itself, it is the decision's one subject's.
    coalesce(p.car_number, (
      select if(count(*) = 1, max(y.car_number), null) from unnest(d.parties) as y where y.role = 'subject'
    )) as driver_number,
    case when p.type = 'disqualification' then 'disqualified' when p.unit = 'laps' then 'lap' else p.type end
      as penalty_type,
    if(p.unit = 'laps' and not coalesce(p.suspended, false), cast(p.amount as int64), null) as laps_deducted,
    -- A drive-through's seconds are what it was turned into.
    if(p.type != 'drive_through' and p.unit = 'seconds', cast(p.amount as int64), null) as penalty_seconds,
    if(p.type = 'grid', cast(p.amount as int64), null) as grid_places,
    if(p.type = 'fine' and p.unit = 'EUR', cast(p.amount as int64), null) as fine_eur,
    if(p.type = 'penalty_points', cast(p.amount as int64), null) as penalty_points,
    coalesce(p.suspended, false) as is_suspended,
    safe.parse_time('%H:%M', d.incident_time) as incident_time,
    d.document,
    doc.offence,
    d.reason_summary as reason
  from {{ source('fia', 'decisions') }} as d
  join {{ ref('fia_documents') }} as doc using (document)
  join {{ ref('stg_openf1__sessions') }} as ses
    on ses.meeting_key = doc.meeting_key and ses.session_name = d.session
  cross join unnest(d.penalties) as p
),

-- A decision can be issued again: the same penalty for the same minute in another document is one,
-- though a document can give the same one more than once (nth). With no minute, the
-- same offence says so, and a car is only disqualified once. Penalties with no effect on the race time
-- are told apart by offence as well: two can come out of one minute.
decisions as (
  select
    * except (document, reason, offence),
    max(document) as document,
    any_value(reason) as reason
  from (
    select
      *,
      if(
        penalty_type != 'disqualified'
          and (incident_time is null or penalty_type not in ('time', 'drive_through', 'stop_go', 'lap')),
        offence, null) as told_apart_by,
      row_number() over (
        partition by document, driver_number, penalty_type, laps_deducted, penalty_seconds, grid_places,
          fine_eur, penalty_points, is_suspended, incident_time
      ) as nth
    from documented
    where driver_number is not null
  )
  group by all
),

-- Race control doesn't announce suspended ones. A car's k-th document for a penalty of a type (and length, for a time penalty) is its k-th message.
unannounced as (
  select d.*
  from (
    select *, row_number() over (
      partition by session_key, driver_number, penalty_type, is_suspended, if(penalty_type = 'time', penalty_seconds, null)
      order by incident_time, document, nth
    ) as k
    from decisions
  ) as d
  left join (
    select session_key, driver_number, penalty_type, if(penalty_type = 'time', penalty_seconds, null) as time_s,
      count(*) as announced
    from imposed
    group by 1, 2, 3, 4
  ) as a
    on not d.is_suspended
    and a.session_key = d.session_key
    and a.driver_number = d.driver_number
    and a.penalty_type = d.penalty_type
    and coalesce(a.time_s, -1) = coalesce(if(d.penalty_type = 'time', d.penalty_seconds, null), -1)
  where d.k > coalesce(a.announced, 0)
),

given as (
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
    in_lap_number,
    lane_duration,
    stop_duration,
    message,
    cast(null as string) as document,
    cast(null as int64) as laps_deducted,
    cast(null as int64) as grid_places,
    cast(null as int64) as fine_eur,
    cast(null as int64) as penalty_points,
    false as is_suspended
  from served
  union all
  select
    farm_fingerprint(format('%s/%d/%s/%t/%d%s', u.document, u.driver_number, u.penalty_type, u.penalty_seconds, u.k,
      if(u.is_suspended, '/suspended', ''))),
    u.session_key,
    u.meeting_key,
    u.session_type,
    u.session_name,
    u.driver_number,
    dr.name_acronym,
    u.penalty_type,
    u.penalty_seconds,
    u.reason,
    u.incident_time,
    null,
    null,
    null,
    case
      when u.is_suspended then 'not_served'
      when u.penalty_type = 'disqualified' then 'disqualified'
      when u.penalty_type in ('time', 'drive_through', 'stop_go', 'lap')
        then if(u.session_type = 'Race', 'race_time', 'next_race')
      when u.penalty_type in ('grid', 'back_of_grid', 'pit_lane_start') then 'grid'
      else 'not_served'
    end,
    null,
    null,
    null,
    null,
    null,
    null,
    u.document,
    u.laps_deducted,
    u.grid_places,
    u.fine_eur,
    u.penalty_points,
    u.is_suspended
  from unannounced as u
  left join {{ ref('stg_openf1__drivers') }} as dr
    on dr.session_key = u.session_key and dr.driver_number = u.driver_number
),

-- Seconds on the race time. An unserved drive-through or stop-go becomes the regulations' time penalty.
costed as (
  select
    *,
    case penalty_type
      when 'time' then penalty_seconds
      when 'drive_through' then {{ var('unserved_drive_through_s') }}
      when 'stop_go' then {{ var('unserved_stop_go_s') }}
    end as race_time_s
  from given
),

-- The official race time says how much was really added, for a car on the lead lap.
checked as (
  select
    c.*,
    e.official_seconds_added,
    sum(if(c.served_how = 'race_time', c.race_time_s, 0)) over (partition by c.session_key, c.driver_number)
      as added_s,
    c.served_how = 'pit_stop' and c.served_message_id is null as is_guess,
    sum(if(c.served_how = 'pit_stop' and c.served_message_id is null, c.race_time_s, 0)) over (
      partition by c.session_key, c.driver_number order by c.imposed_at desc, c.penalty_id
    ) as guessed_s,
    -- The ones only a document has first: it can repeat what another turned it into.
    sum(if(c.served_how = 'race_time', c.race_time_s, 0)) over (
      partition by c.session_key, c.driver_number order by c.document is null, c.imposed_at desc, c.penalty_id
    ) as added_so_far_s
  from costed as c
  left join {{ ref('race_ends') }} as e
    on e.session_key = c.session_key and e.driver_number = c.driver_number and c.session_type = 'Race'
),

settled as (
  select
    * replace (
      case
        -- Not served at the next stop after all, the last given first.
        when is_guess and guessed_s <= official_seconds_added - added_s then 'race_time'
        when served_how = 'race_time' and added_so_far_s <= added_s - official_seconds_added then 'not_added'
        else served_how
      end as served_how
    )
  from checked
)

select
  penalty_id,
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
  -- Added to the car's race time instead, with no stop after it.
  if(served_how = 'race_time', race_time_s, null) as seconds_added_to_result,
  laps_deducted,
  grid_places,
  fine_eur,
  penalty_points,
  is_suspended,
  message,
  document
from settled
