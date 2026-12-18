-- One row per lap a steward's or race director's decision touched: the in-lap and out-lap of a
-- stop where a penalty was served (slower than the car's pace), and laps whose time was deleted
-- (the time stands in the laps data, but didn't count).
with penalty_laps as (
  select
    session_key,
    driver_number,
    lap_number,
    'penalty_served' as effect,
    lap_role,
    penalty_id as message_id,
    penalty_type,
    penalty_seconds,
    reason,
    false as reinstated
  from {{ ref('penalties') }},
    unnest([
      struct(in_lap_number as lap_number, 'in_lap' as lap_role),
      struct(out_lap_number as lap_number, 'out_lap' as lap_role)
    ])
  where affects_lap_times and in_lap_number is not null
),

deletions as (
  select
    message_id,
    session_key,
    date,
    cars[safe_offset(0)].driver_number as driver_number,
    driver_lap_number,
    lap_time_s,
    next_lap_deleted_too,
    reason
  from {{ ref('steward_messages') }}
  where kind in ('lap_deleted', 'lap_time_deleted') and cars[safe_offset(0)].in_session
),

-- The message gives the lap ("LAP 2") or only its time ("TIME 1:30.123"): find it by time,
-- the last such lap begun before the message, should the car have set the time twice.
deleted_laps as (
  select
    d.*,
    coalesce(
      d.driver_lap_number,
      (select max(l.lap_number) from {{ ref('stg_openf1__laps') }} as l
        where l.session_key = d.session_key and l.driver_number = d.driver_number
          and abs(l.lap_duration - d.lap_time_s) < 0.0015
          and (l.date_start is null or l.date_start < d.date))
    ) as lap_number
  from deletions as d
),

reinstatements as (
  select
    session_key,
    date,
    cars[safe_offset(0)].driver_number as driver_number,
    driver_lap_number,
    lap_time_s
  from {{ ref('steward_messages') }}
  where kind = 'lap_reinstated'
),

deleted as (
  select
    d.session_key,
    d.driver_number,
    lap.lap_number,
    'time_deleted' as effect,
    lap.lap_role,
    d.message_id,
    cast(null as string) as penalty_type,
    cast(null as int64) as penalty_seconds,
    d.reason,
    exists(
      select 1 from reinstatements as r
      where r.session_key = d.session_key and r.driver_number = d.driver_number and r.date > d.date
        and (r.driver_lap_number = d.lap_number or abs(r.lap_time_s - d.lap_time_s) < 0.0015)
    ) and lap.lap_role = 'lap' as reinstated
  from deleted_laps as d,
    unnest(array_concat(
      [struct(d.lap_number as lap_number, 'lap' as lap_role)],
      if(d.next_lap_deleted_too, [struct(d.lap_number + 1 as lap_number, 'next_lap' as lap_role)], [])
    )) as lap
  where d.lap_number is not null
)

select * from penalty_laps
union all
select * from deleted
