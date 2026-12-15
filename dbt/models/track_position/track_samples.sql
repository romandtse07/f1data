{{ config(
    materialized='incremental',
    incremental_strategy='insert_overwrite',
    partition_by=session_partitions(),
    cluster_by=['driver_number'],
    on_schema_change='fail',
) }}
-- One row per session and driver: location and car_data as ordered arrays, ready for the
-- crossing_times UDF. Staged once per session (track_samples_sessions()), again if its
-- car_data lands later; insert_overwrite replaces the session's partition in one MERGE.
-- Data that grows within a session isn't noticed: rebuild it with --vars "{session_keys: ...}".
-- depends_on: {{ source('openf1', 'sessions') }}
{% set chosen = track_samples_sessions(not is_incremental()) %}
{% set session_keys = chosen | map(attribute='session_key') | list %}

with sessions as (
  {% if chosen %}
  select * from unnest([
    {%- for s in chosen %}
    struct({{ s.session_key }} as session_key, {{ s.meeting_key }} as meeting_key){{ ',' if not loop.last }}
    {%- endfor %}
  ])
  {% else %}
  select cast(null as int64) as session_key, cast(null as int64) as meeting_key
  limit 0
  {% endif %}
),

-- Exact duplicate rows dropped, so (t, x, y) is unique and the three arrays sort alike.
-- x = y = 0 is the matcher's "no position"; arrays can't hold nulls.
location as (
  select
    session_key,
    driver_number,
    array_agg(t order by t, x, y) as t,
    array_agg(x order by t, x, y) as x,
    array_agg(y order by t, x, y) as y
  from (
    select distinct
      session_key,
      driver_number,
      unix_micros(date) / 1e6 as t,
      if(x is null or y is null, 0, x / 10) as x,
      if(x is null or y is null, 0, y / 10) as y
    from {{ source('openf1', 'location') }}
    where {{ key_filter('session_key', session_keys) }}
      and date is not null
      and driver_number is not null
  )
  group by session_key, driver_number
),

car as (
  select
    session_key,
    driver_number,
    array_agg(tc order by tc, speed) as tc,
    array_agg(speed order by tc, speed) as speed
  from (
    select distinct
      session_key,
      driver_number,
      unix_micros(date) / 1e6 as tc,
      speed / 3.6 as speed
    from {{ source('openf1', 'car_data') }}
    where {{ key_filter('session_key', session_keys) }}
      and date is not null
      and driver_number is not null
      and speed is not null
  )
  group by session_key, driver_number
)

select
  loc.session_key,
  s.meeting_key,
  loc.driver_number,
  loc.t,
  loc.x,
  loc.y,
  coalesce(car.tc, array<float64>[]) as tc,
  coalesce(car.speed, array<float64>[]) as speed,
  -- Whether the session has any car_data, for restaging when it lands.
  car_sessions.session_key is not null as has_car_data,
  current_timestamp() as staged_at
from location as loc
inner join sessions as s on s.session_key = loc.session_key
left join car on car.session_key = loc.session_key and car.driver_number = loc.driver_number
left join (select distinct session_key from car) as car_sessions on car_sessions.session_key = loc.session_key
