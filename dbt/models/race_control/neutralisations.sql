-- When a session was neutralised, from race control's messages: a safety car or VSC from
-- its deployment until TRACK CLEAR, a red flag until the session is started again (or
-- the last call for a standing or rolling start soon after: an extra formation lap calls another). One that turns
-- into another ends there (a VSC into a safety car, either into a red flag). ended_at is null
-- if the messages never say. strategy's neutralised_laps goes by the field's pace instead, which also
-- takes in laps slowed by rain.
with messages as (
  select
    rc.session_key,
    s.session_type,
    s.date_end as session_ends_at,
    rc.meeting_key,
    rc.date,
    rc.lap_number,
    case
      when rc.category = 'SafetyCar' and regexp_contains(rc.message, r'^(VIRTUAL SAFETY CAR|VSC) DEPLOYED') then 'vsc'
      when rc.category = 'SafetyCar' and starts_with(rc.message, 'SAFETY CAR DEPLOYED') then 'safety_car'
      -- 2026 sends it as a plain message, with no flag.
      when rc.flag = 'RED' or starts_with(rc.message, 'RED FLAG - RACE SUSPENDED') then 'red_flag'
      when rc.message = 'TRACK CLEAR' then 'clear'
      when rc.category = 'SessionStatus' and rc.message = 'SESSION STARTED' then 'started'
      when rc.message in ('STANDING START', 'ROLLING START') then 'start_called'
      when rc.flag = 'CHEQUERED' then 'finished'
      when s.session_type != 'Race' and rc.category = 'SessionStatus' and rc.message = 'SESSION FINISHED' then 'finished'
      when s.session_type != 'Race' and rc.message like '%WILL NOT BE RESUMED%' then 'finished'
    end as event
  from {{ ref('stg_openf1__race_control') }} as rc
  join {{ ref('stg_openf1__sessions') }} as s using (session_key)
),

-- Whether the running was over by each message: qualifying has a chequered flag for each part.
running as (
  select
    *,
    coalesce(last_value(if(event in ('finished', 'started'), event, null) ignore nulls) over (
      partition by session_key order by unix_micros(date) range between unbounded preceding and current row
    ) = 'finished', false) as is_over
  from messages
  where event is not null
),

neutralised as (
  select
    m.session_key,
    m.meeting_key,
    m.event as neutralisation_type,
    m.date as started_at,
    m.lap_number as race_lap_number,
    -- Some practices have no message at the end.
    coalesce(
      min(e.date),
      if(m.session_type != 'Race' and m.session_ends_at > m.date, m.session_ends_at, null)
    ) as ended_at
  from running as m
  left join messages as e
    on e.session_key = m.session_key
    and e.date > m.date
    and (
      e.event = 'finished'
      or (m.event = 'red_flag' and e.event = 'started')
      or (m.event = 'safety_car' and e.event in ('clear', 'red_flag'))
      or (m.event = 'vsc' and e.event in ('clear', 'safety_car', 'red_flag'))
    )
  where m.event in ('vsc', 'safety_car', 'red_flag')
    -- A red flag after the chequered flag stops nothing.
    and not m.is_over
  group by 1, 2, 3, 4, 5, m.session_type, m.session_ends_at
),

-- The next red flag: a start called after it is that one's.
in_order as (
  select
    *,
    min(if(neutralisation_type = 'red_flag', started_at, null)) over (
      partition by session_key order by started_at rows between 1 following and unbounded following
    ) as next_red_flag_at
  from neutralised
)

select
  n.session_key,
  n.meeting_key,
  n.neutralisation_type,
  n.started_at,
  n.race_lap_number,
  if(n.neutralisation_type = 'red_flag', coalesce(max(c.date), n.ended_at), n.ended_at) as ended_at
from in_order as n
left join messages as c
  on c.session_key = n.session_key
  and c.event = 'start_called'
  -- Practice starts are called too.
  and c.session_type = 'Race'
  and c.date between n.ended_at and timestamp_add(n.ended_at, interval {{ var('red_start_called_s') }} second)
  and (n.next_red_flag_at is null or c.date < n.next_red_flag_at)
group by n.session_key, n.meeting_key, n.neutralisation_type, n.started_at, n.race_lap_number, n.ended_at
