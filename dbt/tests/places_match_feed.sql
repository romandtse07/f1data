{{ config(severity='warn') }}
-- Each car's place as it starts a lap, from the grid and position_changes, against OpenF1's running
-- order, which the models take only the grid from. Lists races with too many wrong.
with moves as (
  select session_key, passing_driver_number as driver_number, changed_at, 1 as gained
  from {{ ref('position_changes') }}
  where change_type != 'feed_repeat'
  union all
  select session_key, passed_driver_number, changed_at, -1
  from {{ ref('position_changes') }}
  where change_type != 'feed_repeat'
),

-- A little into the lap: the feed can be late.
points as (
  select l.session_key, l.driver_number, l.lap_number, e.grid_position,
    timestamp_add(l.date_start, interval {{ var('feed_late_s') }} second) as checked_at
  from {{ ref('stg_openf1__laps') }} as l
  join {{ ref('race_ends') }} as e using (session_key, driver_number)
  where l.lap_number > 1 and l.date_start is not null
),

places as (
  select p.session_key, p.driver_number, p.lap_number, p.checked_at,
    p.grid_position - coalesce(sum(m.gained), 0) as place
  from points as p
  left join moves as m
    on m.session_key = p.session_key and m.driver_number = p.driver_number and m.changed_at <= p.checked_at
  group by p.session_key, p.driver_number, p.lap_number, p.checked_at, p.grid_position
),

compared as (
  select p.session_key, p.place, f.position
  from places as p
  join {{ ref('stg_openf1__position') }} as f
    on f.session_key = p.session_key and f.driver_number = p.driver_number and f.date <= p.checked_at
  qualify row_number() over (partition by p.session_key, p.driver_number, p.lap_number order by f.date desc) = 1
)

select session_key, count(*) as laps, countif(place != position) / count(*) as wrong_share
from compared
group by 1
having wrong_share > {{ var('places_max_wrong_share') }}
