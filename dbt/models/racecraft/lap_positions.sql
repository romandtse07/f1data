-- Each car's place and gap as it ended each lap of a race or sprint, at the line or in the pit lane.
with starts as (
  select
    l.session_key,
    l.meeting_key,
    l.driver_number,
    l.lap_number,
    l.date_start,
    l.lap_duration,
    -- Only the very next laps: OpenF1 can lack some (Miami 2025).
    if(lead(l.lap_number) over w = l.lap_number + 1, lead(l.date_start) over w, null) as next_start,
    if(lead(l.lap_number, 2) over w = l.lap_number + 2,
      timestamp_sub(lead(l.date_start, 2) over w, interval cast(lead(l.lap_duration) over w * 1000 as int64) millisecond),
      null) as next_start_by_end
  from {{ ref('stg_openf1__laps') }} as l
  join {{ ref('stg_openf1__sessions') }} as s using (session_key)
  where s.session_type = 'Race'
  window w as (partition by l.session_key, l.driver_number order by l.lap_number)
),

-- Three times for a lap's end: its start and length, the next lap's start, and the next lap's end less its
-- length. The middle one, as OpenF1 has the odd start minutes off.
timed as (
  select
    *,
    timestamp_add(date_start, interval cast(lap_duration * 1000 as int64) millisecond) as by_length
  from starts
),

likely as (
  select
    t.*,
    case
      when by_length is not null and next_start is not null and next_start_by_end is not null
        then (select e from unnest([by_length, next_start, next_start_by_end]) as e order by e limit 1 offset 1)
      -- Two only, as on the last laps. A next lap begun late is made up (Monza 2023), unless the race was stopped.
      when by_length is not null and next_start is not null
        and not exists (
          select 1 from {{ ref('neutralisations') }} as n
          where n.session_key = t.session_key and n.neutralisation_type = 'red_flag'
            and n.started_at < t.next_start and coalesce(n.ended_at, t.next_start) > t.date_start
        )
        then least(by_length, next_start)
      else coalesce(next_start, by_length, next_start_by_end)
    end as likely_end
  from timed as t
),

-- The next lap's start itself, where it is about right.
laps as (
  select
    session_key,
    meeting_key,
    driver_number,
    lap_number,
    if(abs(timestamp_diff(next_start, likely_end, millisecond)) <= {{ var('line_clear_s') }} * 1000, next_start, likely_end)
      as ended_at
  from likely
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
