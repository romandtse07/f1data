-- Each car's place and gap as it ended each lap of a race or sprint, at the line or in the pit lane.
with laps as (
  select
    l.session_key,
    l.meeting_key,
    l.driver_number,
    l.lap_number,
    -- A lap ends where the next begins: after a red flag on lap 1, its own start can be the restart's.
    coalesce(
      lead(l.date_start) over (partition by l.session_key, l.driver_number order by l.lap_number),
      timestamp_add(l.date_start, interval cast(l.lap_duration * 1000 as int64) millisecond)
    ) as ended_at
  from {{ ref('stg_openf1__laps') }} as l
  join {{ ref('stg_openf1__sessions') }} as s using (session_key)
  where s.session_type = 'Race'
),

-- The feed's last word on the car's place by then.
places as (
  select l.session_key, l.driver_number, l.lap_number, max_by(p.position, p.date) as position
  from laps as l
  join {{ ref('stg_openf1__position') }} as p
    on p.session_key = l.session_key and p.driver_number = l.driver_number and p.date <= l.ended_at
  group by 1, 2, 3
),

-- Behind the first car to end the same lap, so a lapped car's gap is a time too.
gaps as (
  select *, min(ended_at) over (partition by session_key, lap_number) as first_ended_at
  from laps
),

-- A red flag between the two: the gap would be the stoppage.
stopped as (
  select distinct g.session_key, g.driver_number, g.lap_number
  from gaps as g
  join {{ ref('neutralisations') }} as n
    on n.session_key = g.session_key
    and n.neutralisation_type = 'red_flag'
    and n.started_at < g.ended_at
    and coalesce(n.ended_at, g.ended_at) > g.first_ended_at
)

select
  g.session_key,
  g.meeting_key,
  g.driver_number,
  g.lap_number,
  g.ended_at,
  p.position,
  if(x.session_key is null, timestamp_diff(g.ended_at, g.first_ended_at, millisecond) / 1000, null) as gap_to_leader_s
from gaps as g
left join places as p using (session_key, driver_number, lap_number)
left join stopped as x using (session_key, driver_number, lap_number)
