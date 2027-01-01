-- Every lap of every session, with what it was run in, to filter and group by. Nothing is left out:
-- is_representative is the usual filter for corners and straights, is_pace_lap for lap times, and the
-- columns they are made of are here to choose others.
with laps as (
  select
    l.*,
    s.session_type,
    -- A lap with no time ends where the next begins; failing that, all we have is its start.
    coalesce(
      timestamp_add(l.date_start, interval cast(l.lap_duration * 1000 as int64) millisecond),
      if(lead(l.lap_number) over car = l.lap_number + 1, lead(l.date_start) over car, null),
      l.date_start
    ) as date_end,
    lead(l.lap_number) over car = l.lap_number + 1 and lead(l.is_pit_out_lap) over car as is_before_out_lap
  from {{ ref('stg_openf1__laps') }} as l
  join {{ ref('stg_openf1__sessions') }} as s using (session_key)
  window car as (partition by l.session_key, l.driver_number order by l.lap_number)
),

checks as (
  select session_key, driver_number, lap_number, any_value(lap_err_s) as timing_error_s, logical_or(is_clean_lap) as is_clean_lap
  from {{ ref('segment_times') }}
  where method = '{{ var('centerline_method') }}'
  group by 1, 2, 3
),

-- Where two stints overlap by a lap, as in stint_laps.
tyres as (
  select
    l.session_key,
    l.driver_number,
    l.lap_number,
    st.stint_number,
    st.compound,
    coalesce(st.tyre_age_at_start, 0) + l.lap_number - st.lap_start as tyre_age
  from laps as l
  join {{ ref('stg_openf1__stints') }} as st
    on st.session_key = l.session_key
    and st.driver_number = l.driver_number
    and l.lap_number between st.lap_start and coalesce(st.lap_end, l.lap_number)
  qualify row_number() over (
    partition by l.session_key, l.driver_number, l.lap_number
    order by if(l.session_type = 'Race', st.stint_number, -st.stint_number)
  ) = 1
),

weather as (
  select
    session_key,
    date,
    lead(date) over (partition by session_key order by date) as next_date,
    track_temperature,
    air_temperature,
    rainfall
  from {{ ref('stg_openf1__weather') }}
),

neutralised as (
  select distinct l.session_key, l.driver_number, l.lap_number
  from laps as l
  join {{ ref('neutralisations') }} as n
    on n.session_key = l.session_key
    and n.started_at <= l.date_end
    and (n.ended_at is null or n.ended_at > l.date_start)
),

-- The first lap each car starts after a red flag, but for its lap out of the pits: a start, as lap 1 is. Cars
-- leave the pits around the time the flag ends, so an out-lap can begin either side of it.
restarts as (
  select distinct session_key, driver_number, lap_number
  from (
    select
      l.session_key,
      l.driver_number,
      l.lap_number,
      row_number() over (
        partition by l.session_key, l.driver_number, n.started_at order by l.lap_number
      ) as nth
    from laps as l
    join {{ ref('neutralisations') }} as n
      on n.session_key = l.session_key
      and n.neutralisation_type = 'red_flag'
      and l.date_start >= n.ended_at
    -- Lap 1's start time can be wrong, after lap 2's.
    where l.session_type = 'Race' and l.lap_number > 1 and not coalesce(l.is_pit_out_lap, false)
  )
  where nth = 1
),

-- By time and never by the stop's lap_number, which is wrong on some. An estimated visit's entry is only
-- about right, but it has an out-lap after it.
in_laps as (
  select distinct l.session_key, l.driver_number, l.lap_number
  from laps as l
  join {{ ref('pit_visits') }} as v
    on v.session_key = l.session_key
    and v.driver_number = l.driver_number
    and not v.is_estimated
    and v.lane_in >= l.date_start
    and v.lane_in < l.date_end
),

described as (
  select
    format('%d-%d-%d', l.session_key, l.driver_number, l.lap_number) as lap_key,
    format('%d-%d', l.session_key, l.driver_number) as entry_key,
    l.session_key,
    l.session_type,
    l.driver_number,
    l.lap_number,
    l.date_start,
    l.lap_duration,
    l.duration_sector_1,
    l.duration_sector_2,
    l.duration_sector_3,
    l.st_speed as speed_trap_kmh,
    l.i1_speed as intermediate_1_kmh,
    l.i2_speed as intermediate_2_kmh,
    t.stint_number,
    t.compound,
    t.tyre_age,
    w.track_temperature,
    w.air_temperature,
    w.rainfall as is_raining,
    if(t.compound in ('INTERMEDIATE', 'WET'), true, w.rainfall) as is_wet,
    coalesce(l.is_pit_out_lap, false) as is_out_lap,
    coalesce(l.is_before_out_lap, false) or p.lap_number is not null as is_in_lap,
    if(l.date_start is not null, n.lap_number is not null, null) as is_neutralised,
    r.lap_number is not null as is_restart_lap,
    tr.share_in_traffic,
    c.timing_error_s,
    coalesce(c.is_clean_lap, false) as is_clean_lap,
    l.lap_duration / min(l.lap_duration) over (partition by l.session_key) as ratio_to_fastest
  from laps as l
  left join checks as c using (session_key, driver_number, lap_number)
  left join tyres as t using (session_key, driver_number, lap_number)
  left join in_laps as p using (session_key, driver_number, lap_number)
  left join neutralised as n using (session_key, driver_number, lap_number)
  left join restarts as r using (session_key, driver_number, lap_number)
  left join {{ ref('traffic') }} as tr using (session_key, driver_number, lap_number)
  left join weather as w
    on w.session_key = l.session_key
    and l.date_start >= w.date
    and (l.date_start < w.next_date or w.next_date is null)
),

flagged as (
  select
    *,
    coalesce(is_clean_lap and if(
      session_type = 'Race',
      lap_number > 1 and not is_out_lap and not is_in_lap and not is_neutralised,
      ratio_to_fastest <= {{ var('push_lap_ratio') }}
        and row_number() over (partition by entry_key, is_clean_lap order by lap_duration is null, lap_duration, lap_number) = 1
    ), false) as is_representative,
    -- The same laps whether or not their segments could be timed: the lap time doesn't come from positions.
    -- That check was also what left out most restarts.
    coalesce(lap_duration is not null and if(
      session_type = 'Race',
      lap_number > 1 and not is_out_lap and not is_in_lap and not is_neutralised and not is_restart_lap,
      ratio_to_fastest <= {{ var('push_lap_ratio') }}
        and row_number() over (partition by entry_key order by lap_duration is null, lap_duration, lap_number) = 1
    ), false) as is_pace_lap
  from described
)

select
  * except (session_type),
  speed_trap_kmh - percentile_cont(if(is_pace_lap, speed_trap_kmh, null), 0.5) over (partition by session_key)
    as speed_trap_vs_field_kmh
from flagged
