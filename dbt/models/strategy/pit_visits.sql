-- Race and sprint pit lane visits by time, and which ones served a penalty. By time and never by
-- lap_number, which is wrong on some stops (Australia 2026). A stop sent twice is one visit.
with visits as (
  select
    p.session_key,
    p.driver_number,
    timestamp_sub(p.date, interval cast(coalesce(p.lane_duration, {{ var('pit_lane_default_s') }}) * 1000 as int64) millisecond)
      as lane_in,
    p.date as lane_out,
    p.is_estimated
  from {{ ref('pit_stops') }} as p
  join {{ ref('stg_openf1__sessions') }} as s using (session_key)
  where s.session_type = 'Race'
  qualify coalesce(
    timestamp_diff(p.date, lag(p.date) over (partition by p.session_key, p.driver_number order by p.date), second)
      > {{ var('pit_lane_repeat_s') }}, true)
),

-- The visit a penalty was served in, found as penalties does: the first after it was given. A
-- drive-through or stop-go is no stop for tyres; a time penalty is held at an ordinary one.
served as (
  select v.session_key, v.driver_number, v.lane_out, p.served_how
  from visits as v
  join {{ ref('penalties') }} as p
    on p.session_key = v.session_key
    and p.driver_number = v.driver_number
    and p.served_how in ('pit_lane', 'pit_stop')
    and p.in_lap_number is not null
    and v.lane_out > p.imposed_at
  qualify row_number() over (partition by p.penalty_id order by v.lane_out) = 1
),

-- The first segment boundary the car crosses back on track.
rejoined as (
  select v.session_key, v.driver_number, v.lane_out, min(coalesce(c.speed_fit, c.linear)) as rejoined_at
  from visits as v
  join {{ ref('track_crossings') }} as c
    on c.session_key = v.session_key
    and c.driver_number = v.driver_number
    and coalesce(c.speed_fit, c.linear) > v.lane_out
    and coalesce(c.speed_fit, c.linear) <= timestamp_add(v.lane_out, interval {{ var('pit_rejoin_max_s') }} second)
  group by 1, 2, 3
)

select
  v.session_key,
  v.driver_number,
  v.lane_in,
  v.lane_out,
  -- Places lost from here to there are down to the visit: the feed drops a car as it turns in, and
  -- can take until it is back on track to say who got by.
  timestamp_sub(v.lane_in, interval {{ var('pit_entry_slack_s') }} second) as loses_from,
  greatest(timestamp_add(v.lane_out, interval {{ var('pit_exit_slack_s') }} second),
    coalesce(any_value(r.rejoined_at), v.lane_out)) as loses_until,
  coalesce(logical_or(s.served_how = 'pit_lane'), false) as is_penalty,
  coalesce(logical_or(s.served_how = 'pit_stop'), false) as holds_time_penalty,
  v.is_estimated
from visits as v
left join served as s using (session_key, driver_number, lane_out)
left join rejoined as r using (session_key, driver_number, lane_out)
group by v.session_key, v.driver_number, v.lane_in, v.lane_out, v.is_estimated
