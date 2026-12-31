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

-- What the race was under during the visit; the first here, if it changed.
neutral as (
  select
    v.session_key,
    v.driver_number,
    v.lane_out,
    array_agg(n.neutralisation_type order by
      case n.neutralisation_type when 'red_flag' then 1 when 'safety_car' then 2 else 3 end limit 1)[offset(0)] as made_under
  from visits as v
  join {{ ref('neutralisations') }} as n
    on n.session_key = v.session_key
    and n.started_at <= v.lane_out
    and (n.ended_at is null or n.ended_at > v.lane_in)
  group by 1, 2, 3
),

-- The lap it came in on, by when the car's laps began.
in_laps as (
  select v.session_key, v.driver_number, v.lane_out, max(l.lap_number) as in_lap
  from visits as v
  join {{ ref('stg_openf1__laps') }} as l
    on l.session_key = v.session_key
    and l.driver_number = v.driver_number
    and (l.lap_number = 1 or l.date_start <= v.lane_in)
  group by 1, 2, 3
)

select
  v.session_key,
  v.driver_number,
  v.lane_in,
  v.lane_out,
  -- Places lost from here to there are down to the visit: the feed drops a car as it turns in, and
  -- it is still getting up to speed just after it comes out.
  timestamp_sub(v.lane_in, interval {{ var('pit_entry_slack_s') }} second) as loses_from,
  timestamp_add(v.lane_out, interval {{ var('pit_rejoin_s') }} second) as loses_until,
  coalesce(logical_or(s.served_how = 'pit_lane'), false) as is_penalty,
  coalesce(logical_or(s.served_how = 'pit_stop'), false) as holds_time_penalty,
  v.is_estimated,
  coalesce(any_value(n.made_under), 'green') as made_under,
  any_value(i.in_lap) as in_lap
from visits as v
left join served as s using (session_key, driver_number, lane_out)
left join neutral as n using (session_key, driver_number, lane_out)
left join in_laps as i using (session_key, driver_number, lane_out)
group by v.session_key, v.driver_number, v.lane_in, v.lane_out, v.is_estimated
