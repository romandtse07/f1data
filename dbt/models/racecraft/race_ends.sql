-- Both ends of each car's race or sprint: its grid place, and when it crossed the line for the last
-- time. Nothing here is the result: the official gap is only used for the seconds added to it.
with laps as (
  select l.*
  from {{ ref('stg_openf1__laps') }} as l
  join {{ ref('stg_openf1__sessions') }} as s using (session_key)
  where s.session_type = 'Race'
),

-- After a red flag on lap 1, OpenF1 can give the restart as its start (Japan, Monaco 2024: lap 2 then
-- starts before it, or seconds after), and it has no early laps at all for Miami 2025. The first
-- overtake shows the race was on; anywhere else it could be from the formation lap.
starts as (
  select session_key, any_value(s.date_start) as scheduled_at,
    if(
      coalesce(min(if(l.lap_number = 2, l.date_start, null))
        >= timestamp_add(min(if(l.lap_number = 1, l.date_start, null)), interval 30 second), false),
      min(l.date_start),
      least(min(l.date_start), coalesce(timestamp_sub(any_value(o.first_at), interval 1 second), min(l.date_start)))
    ) as started_at
  from laps as l
  join {{ ref('stg_openf1__sessions') }} as s using (session_key)
  left join (
    select o.session_key, min(o.date) as first_at
    from {{ ref('stg_openf1__overtakes') }} as o
    join {{ ref('stg_openf1__sessions') }} as os using (session_key)
    where o.date >= os.date_start
    group by 1
  ) as o using (session_key)
  group by 1
),

-- The feed's last places before the scheduled start; its first for a car it only has later.
grid as (
  select p.session_key, p.meeting_key, p.driver_number, s.started_at, p.position as grid_position
  from {{ ref('stg_openf1__position') }} as p
  join starts as s using (session_key)
  where p.date <= greatest(s.scheduled_at, s.started_at)
  qualify row_number() over (
    partition by p.session_key, p.driver_number
    order by p.date <= s.scheduled_at desc, if(p.date <= s.scheduled_at, p.date, null) desc, p.date
  ) = 1
),

-- The last lap a car completed. Some have one more on record, begun after the flag and never timed.
last_laps as (
  select
    l.session_key,
    l.driver_number,
    l.lap_number as last_lap,
    timestamp_add(l.date_start, interval cast(l.lap_duration * 1000 as int64) millisecond) as finished_at,
    r.gap_to_leader_s
  from laps as l
  left join {{ ref('stg_openf1__session_result') }} as r using (session_key, driver_number)
  where l.lap_duration is not null or l.lap_number <= r.number_of_laps
  qualify row_number() over (partition by l.session_key, l.driver_number order by l.lap_number desc) = 1
),

-- What the official gaps have beyond the gaps at the line, against the median car on the lead lap:
-- most have no penalty, and one car's bad lap time doesn't move it.
gaps as (
  select session_key, driver_number, ahead_s - percentile_cont(ahead_s, 0.5) over (partition by session_key) as added_s
  from (
    select *, gap_to_leader_s - timestamp_diff(finished_at, min(finished_at) over (partition by session_key), millisecond) / 1000
      as ahead_s
    from last_laps
    where gap_to_leader_s is not null and finished_at is not null
  )
)

select
  g.session_key,
  g.meeting_key,
  g.driver_number,
  g.started_at,
  g.grid_position,
  l.last_lap,
  l.finished_at,
  -- Penalties come in fives; anything else is a lap time or start that is off.
  if(g2.added_s > -{{ var('line_clear_s') }} and abs(g2.added_s - round(g2.added_s / 5) * 5) < {{ var('line_clear_s') }},
    cast(round(g2.added_s / 5) * 5 as int64), null) as official_seconds_added
from grid as g
left join last_laps as l using (session_key, driver_number)
left join gaps as g2 using (session_key, driver_number)
