-- When a race or sprint was neutralised, from race control's messages: a safety car or VSC from
-- its deployment until TRACK CLEAR, a red flag until the session is started again. One that turns
-- into another ends there (a VSC into a safety car, either into a red flag). ended_at is null
-- if the messages never say. strategy's neutralised_laps goes by the field's pace instead, which also
-- takes in laps slowed by rain.
with messages as (
  select
    rc.session_key,
    rc.meeting_key,
    rc.date,
    rc.lap_number,
    case
      when rc.category = 'SafetyCar' and regexp_contains(rc.message, r'^(VIRTUAL SAFETY CAR|VSC) DEPLOYED') then 'vsc'
      when rc.category = 'SafetyCar' and starts_with(rc.message, 'SAFETY CAR DEPLOYED') then 'safety_car'
      when rc.flag = 'RED' then 'red_flag'
      when rc.message = 'TRACK CLEAR' then 'clear'
      when rc.category = 'SessionStatus' and rc.message = 'SESSION STARTED' then 'started'
      when rc.flag = 'CHEQUERED' then 'finished'
    end as event
  from {{ ref('stg_openf1__race_control') }} as rc
  join {{ ref('stg_openf1__sessions') }} as s using (session_key)
  where s.session_type = 'Race'
)

select
  m.session_key,
  m.meeting_key,
  m.event as neutralisation_type,
  m.date as started_at,
  m.lap_number as race_lap_number,
  min(e.date) as ended_at
from messages as m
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
  and not exists (
    select 1 from messages as f
    where f.session_key = m.session_key and f.event = 'finished' and f.date <= m.date
  )
group by 1, 2, 3, 4, 5
